# 本地审计平台

把每次 Agent 运行（`host.chat.submit` 或游戏内 `AI <内容>` / `AI 聊天 <内容>` /
`@ai <内容>` 触发的 `run_agent`）
的 trace、输入/输出消息、工具调用、token 用量、耗时与错误持久化到本地 SQLite，
并提供一个实时 Web UI。数据默认只留在本机，不需要 `LOGFIRE_TOKEN`，也不占用
产品端口 `8080`。

平台没有内置示例数据源：列表里的每一条记录都来自 Host 进程写入的真实请求。

## 快速开始

```bash
# 一条命令：Host + 审计前端，并自动打开浏览器
python cli.py serve --audit
```

`--audit` 会在 `127.0.0.1:8765` 启动审计前端并打开浏览器；端口被占用时用
`--audit-port` 换一个，仍失败则 Host 照常启动，只打印警告。也可以分开运行：

```bash
# 终端 1：启动 Host（默认把真实 trace 写入 data/audit.sqlite3）
python cli.py serve

# 终端 2：启动查看器
python tools/audit_viewer.py
```

打开 <http://127.0.0.1:8765>。在游戏里发一条 `AI 你好`（或 `AI 聊天 你好` /
`@ai 你好`），请求会在受理时
立即以 `running` 状态出现，结束后更新为 `ok` / `error`，SSE 会自动刷新。

常用参数：

```bash
python tools/audit_viewer.py \
  --host 127.0.0.1 \
  --port 8765 \
  --db data/audit.sqlite3
```

`--db` 必须与 Host 使用的数据库一致；默认两边都是 `data/audit.sqlite3`。

## 审计写入

审计是默认开启的，由 `config.json` 控制：

```json
"logfire": {
  "audit_db": "data/audit.sqlite3"
}
```

- `audit_db` 设为 `null` 可关闭本地审计；
- 环境变量 `MCBE_AUDIT_DB` 优先于配置，可临时切换数据库路径；设为空白可临时关闭；
- 即使 `logfire.enabled` 为 `false`，本地审计仍会工作（此时不会上传任何数据）。

接入后 `config/observability.py` 会向 Logfire 的
`additional_span_processors` 追加一个 `BatchSpanProcessor`（250ms 调度），
不会在 Agent 事件循环里同步写盘。Host 在受理请求时额外写一条 `running` 行，
因此长耗时请求不必等 span 结束才可见。

**隐私说明**

- 审计需要消息正文，因此开启审计时会自动启用 `include_content=True`。
  正文只写入本地 SQLite。
- 如果同时配置了 `LOGFIRE_TOKEN`，同一份 trace（含正文）也会上传到 Logfire。
  需要纯本地时设置 `logfire.send_to_logfire: "never"` 或移除 token。
- API 只监听 `127.0.0.1`（可用 `--host` 修改），没有远程鉴权，不要直接暴露到公网。

## 数据模型

SQLite 三张表（`tools/audit/store.py`）：

| 表 | 主键 | 内容 |
|----|------|------|
| `requests` | `id`（= `gen_ai.agent.call.id` / 宿主 `response_id`） | 玩家、会话、provider 实例、模型、状态、开始/结束时间、耗时、输入/输出 token、错误、输入预览、最终输出、完整消息 JSON、根 span 属性 |
| `spans` | `(trace_id, span_id)` | trace 树：parent、名称、kind、scope、operation、状态、纳秒起止、属性 JSON、事件 JSON |
| `events` | 自增 `seq` | 请求变更流；SSE 用它做增量推送与断线续传 |

请求状态：

- `running`：Host 已受理（或已看到子 span），根 span 尚未结束；
- `ok`：运行成功并产生最终结果；
- `error`：运行失败或被取消（错误类型/消息写入 `error_code` / `error_message`）；
- `incomplete`：根 span 结束但没有最终结果（仅作为兜底，不会覆盖已写入的终态）。

其他约定：

- trace 归并依据 `gen_ai.agent.call.id`；无 call id 的 span（如 httpx）仍存档，
  但不单独生成请求。
- `scope` 以 `logfire` 开头的内部配置 span 会被忽略。
- 文本字段有截断上限（消息 200k 字符、span 属性 400k 字符），避免单条记录撑爆数据库。
- provider 优先显示 Host 传入的 provider 实例名（`main` / `gemini` 等）；
  缺失时退回 instrumentation 的 `gen_ai.provider.name`。

## 会话聚合

审计仍以「一轮 Agent run = 一条 `requests` 行 = 一个 trace」为粒度；会话视图只是在
查询层按 `(player, conversation)` 聚合同一玩家的多轮请求，不新增表，也不改变写入路径。

- 归并键为请求行的 `player` + `conversation`；`conversation` 为空或 `NULL` 时归入
  `(default)` 分组。没有 `player` 的请求（如异常数据）不参与会话聚合。
- 标题取该会话中**最早一条非空** `input_preview`；没有输入内容时回落到 conversation id。
- 汇总字段：轮次数、首次/最后活动时间、成功数、失败数、输入/输出 token 合计。
- 排序：最后活动时间倒序；时间相同再用 `player`、`conversation` 升序，保证分页稳定。
- 会话内轮次按 `COALESCE(started_at, created_at)` 升序返回；每轮仍带自己的 request id、
  trace id、状态、错误码、耗时和 token。输出预览截断到 500 字符，完整正文用
  `/api/requests/{id}` 查看。
- 同一会话的多轮不会合并 trace；每轮仍是独立 trace，前端按 request id 去重展示。

## HTTP API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/` | 单页前端 |
| GET | `/api/health` | 健康检查 |
| GET | `/api/meta` | 数据库路径、facets（玩家/provider/模型）、统计 |
| GET | `/api/stats` | 总数、成功/失败/运行中/未完成、平均与 P95 耗时、token 合计 |
| GET | `/api/sessions` | 会话聚合列表；参数 `limit` `offset` `player`，返回 `{items,total,limit,offset}` |
| GET | `/api/sessions/{player}/{conversation}` | 会话概要 + 轮次列表；路径参数需 URL 编码，无匹配时返回 404 |
| GET | `/api/requests` | 分页列表；参数 `limit` `offset` `player` `status` `provider` `q` `min_duration_ms` `max_duration_ms` `since` `until` |
| GET | `/api/requests/{id}` | 详情：`request` + `spans` + `events` + `messages` + `tools` + `chats` |
| GET | `/api/requests/{id}/spans` | 单独取 trace span |
| GET | `/api/requests/{id}/events` | 请求的变更事件 |
| GET | `/api/traces/{trace_id}` | 按 trace 查询请求与 span |
| GET | `/api/events` | SSE 增量流；支持 `Last-Event-ID` 头或 `last_seq` 参数续传 |

SSE 每 350ms 轮询 `events` 表，心跳 10 秒；事件帧带自增 `id`，浏览器断线重连时
自动携带 `Last-Event-ID`，不会丢事件。跨进程同样有效，因为事件流存在 SQLite 里。
会话视图会按 `request.started` / `request.updated` / `request.finished` 自动刷新会话列表
和当前打开的会话时间线；同一 request 只渲染一次。

## 前端

### 架构与构建

审计前端是 React 19 + Ant Design 6 的单页应用，源码在 `tools/audit/web/`，由
Vite + `vite-plugin-singlefile` 构建成**一个** `tools/audit/static/index.html`：

- 构建产物内联全部 JS/CSS，不引用 CDN 或外部 asset；运行时不需要 Node，也不需要给
  stdlib `server.py` 增加静态资源路由。
- `tools/audit/server.py` 仍然只返回 `static/index.html`，`/api/*` 与 SSE 路径不变。
- 提交的 `static/index.html` 是构建产物，不要手改；修改 UI 请改 `tools/audit/web/src/**`
  后重新构建。
- `ConfigProvider` 使用 `zhCN` locale 与 Ant Design 主题算法；深色/浅色选择写入
  `localStorage`，首次访问跟随 `prefers-color-scheme`。

开发与构建（Node.js 22+、pnpm 11+）：

```bash
cd tools/audit/web
pnpm install
pnpm dev          # http://127.0.0.1:5174，/api 代理到 127.0.0.1:8765
pnpm typecheck    # tsc --noEmit
pnpm build        # 类型检查 + 生成 ../static/index.html
```

开发时先启动 `python tools/audit_viewer.py`（或 `python cli.py serve --audit`）提供 API，
再开 `pnpm dev`。`pnpm build` 的输出会覆盖 `tools/audit/static/index.html`，提交前确认
`pnpm typecheck` 与 `pnpm build` 都通过。

### 信息架构

参考 Langfuse / LangSmith / Jaeger 的信息架构：

- 顶部切换「会话 / 请求」；默认展示会话视图；SSE 连接状态以 Badge 显示。
- 会话视图：左侧为按最后活动时间倒序的会话卡片（标题、轮次数、成功/失败、token）；
  右侧显示会话概要与轮次时间线，点击某一轮进入该 request 的 Overview / Messages /
  Tools / Usage / Raw 详情，可返回会话。
- 请求视图：左侧为原始请求表格 + 状态 chip、玩家、时间范围、全文搜索；新请求通过 SSE
  插入并短暂高亮。
- 右侧五个分区：
  - **Overview**：请求元信息 + trace 瀑布图（按 operation 着色，点击展开 span 属性/事件）；
  - **Messages**：按 role 渲染对话与 tool call/result；
  - **Tools**：工具名、状态、耗时、参数与结果；
  - **Usage**：token 汇总与每次模型调用明细；
  - **Raw JSON**：完整详情，可复制。
- 深色/浅色主题（跟随系统，可手动切换并记住）；窄屏（<992px）左侧列表收进 `Drawer`，
  表格使用横向滚动，不产生整页横向溢出。
- 所有动态文本都通过 React children 渲染（默认转义），不使用
  `dangerouslySetInnerHTML`，也不把用户数据拼进 HTML 字符串。

## 测试

```bash
pytest
```

覆盖：

- `tests/test_audit_store.py`：持久化、筛选分页、统计、事件游标、span 归属、终态保护，
  以及会话分组、标题选择、轮次顺序、`(default)` 分组、CJK、分页边界；
- `tests/test_audit_exporter.py`：用真实 SDK `ReadableSpan` 验证成功/失败映射、
  消息与 token、工具计数、幂等、忽略 logfire span；
- `tests/test_audit_api.py`：JSON API、静态页、404、SSE `Last-Event-ID` 续传，
  以及 `/api/sessions` 列表/筛选/分页、会话详情、URL 编码与原始请求视图保持；
- `tests/test_audit_integration.py`：产品启动配置下真实 span 落库，以及
  `AgentApplication` 受理即写 `running`、结束写终态；
- `tests/test_observability.py`：审计默认开启、环境变量覆盖、关闭开关、失败降级。

涉及前端源码时额外运行：

```bash
cd tools/audit/web
pnpm typecheck
pnpm build
```

提交的 `static/index.html` 必须与源码构建结果一致；构建产物应保持单文件，不出现外部
`<script src>` 或 `<link rel="stylesheet">` URL。

## 文件

| 文件 | 作用 |
|------|------|
| `tools/audit_viewer.py` | 启动入口 |
| `tools/audit/store.py` | SQLite schema 与读写 |
| `tools/audit/span_mapping.py` | `ReadableSpan` -> 请求/span 记录 |
| `tools/audit/exporter.py` | `SpanExporter` + `BatchSpanProcessor` 工厂 |
| `tools/audit/server.py` | stdlib HTTP API + SSE |
| `tools/audit/static/index.html` | 构建后的单文件前端（提交，勿手改） |
| `tools/audit/web/` | React + Ant Design 前端源码、Vite 配置与 pnpm 锁文件 |
| `tools/audit/web/src/` | 页面、API 客户端、主题与组件 |
| `config/observability.py` | 审计默认接入、请求开始/结束记录 |

## 限制

- 仅本地单机使用，无登录/鉴权。
- 不做自动清理/保留策略；长期运行请自行归档或删除 `data/audit.sqlite3`。
- 真实 MCBE 客户端流量尚未在本机实机验证；数据通路已用离线 `FunctionModel`
  与 `tests/test_audit_integration.py` 验证，接入真实服务后用查看器确认请求出现即可。
