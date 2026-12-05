# Research: 本地审计前端（会话优先 UX）可采用的成熟方案

- **Query**: 当前 `tools/audit/static/index.html`（vanilla HTML/CSS/JS，由 stdlib HTTP 服务）难用；有哪些成熟、已构建好的前端/框架可以替换或显著改善，推荐一条具体路径。
- **Scope**: mixed（仓库现状 + 外部产品/框架）
- **Date**: 2026-12-06
- **版本/star 数据**: 通过 GitHub API、npm registry、Firecrawl 抓取，时间点为 2026-12-05/06；实现前需重新核对。

## 0. 结论摘要（先看这段）

1. **当前 PRD 的 Out of Scope 直接挡住了所有“成熟框架/成熟产品”方案**：`prd.md:154` 明确写“不引入 Web 框架；审计前端继续使用 stdlib HTTP + 单页静态文件”。因此本文件推荐的任何 React/Vue/Svelte 方案或外部产品，都必须先修改这条 Out of Scope；否则只能做 vanilla 重构。
2. **若允许修改 Out of Scope，推荐：React + Ant Design + Vite 的“单文件构建”方案**。Vite 用 `vite-plugin-singlefile` 把 JS/CSS 内联成一个 `tools/audit/static/index.html`，继续由现有 stdlib `server.py` 直接返回；运行时不需要 Node，也不需要新增服务。保留 `/api/sessions`、`/api/requests`、`/api/events` 和 SQLite。
3. **如果希望“零前端维护”，最佳成熟产品是 OpenObserve**：单二进制、默认 SQLite + 本地磁盘、原生 OTLP；开源版就自带 `AI Observability > Sessions`，按 `gen_ai.conversation.id` 聚合、带 turn 时间线、工具调用和 View Trace。它比 Grafana/Tempo、SigNoz、Uptrace、Langfuse 轻得多，也比 Jaeger（尚无会话视图）更贴合 R6。
4. **Logfire 是“零代码”的已有集成**：Pydantic AI 已经发出 `gen_ai.conversation.id`，Logfire Agents > Runs 按 conversation chip 分组，run 详情有 Summary/Tools/Messages/Trace。但非企业版只能上云；自托管是 Enterprise 的 Helm/K8s 方案，不符合“默认本地离线”。
5. **不建议作为默认**：Grafana + Tempo（无 LLM 会话视图、需 Grafana）、SigNoz/Uptrace（重依赖）、Langfuse（6 个服务、16 GiB 推荐）、Phoenix（ELv2、会话模型很好但需另起容器）、Jaeger（会话视图 PR 未合并）、htmx/Streamlit（不能实质改善 UX）。

---

## 1. 仓库现状（与本任务直接相关）

### 1.1 文件与职责

| 文件 | 现状 | 对本任务的意义 |
|---|---|---|
| `tools/audit/static/index.html` | 1,671 行单文件，手写 CSS/JS；无构建链、无外部资源 | 要替换/重构的主体 |
| `tools/audit/server.py` | stdlib `ThreadingHTTPServer`；`/` 返回 `index.html`；提供 `/api/*` + SSE | 推荐方案继续复用它 |
| `tools/audit/store.py` | SQLite `requests/spans/events`；`list_sessions` / `get_session_turns` 已实现 | `/api/sessions` 的数据层已就绪 |
| `tools/audit/exporter.py` | `SpanExporter` + `BatchSpanProcessor`，写入 SQLite | 外部 OTLP 方案可并列增加 exporter |
| `config/observability.py` | Logfire 配置 + 本地审计写入；`record_request_start/finished` | 决定 trace 如何到达审计 DB |
| `config/settings.py` | `LogfireConfig.audit_db`、`send_to_logfire`、`base_url` | 外部后端/OTLP 的配置落点 |
| `cli.py` | `serve --audit` 启动 Host + 审计前端 | 可扩展 `--audit-backend` |
| `tools/audit_viewer.py` | 独立启动审计查看器 | 可保留为默认入口 |
| `services/agent/agent_core.py` | `run_stream_events(..., conversation_id=conversation_id or None)` | 会话键已经进入 OTel |
| `tools/audit/span_mapping.py` | 读取 `gen_ai.conversation.id` 与 `metadata.player_name` | 外部 LLM UI 可直接复用 |
| `MCBE-AI-Agent-addon/package.json` | 已有 pnpm / Node 工具链 | Node 构建并非全新引入 |

### 1.2 当前前端能力清单（替换时必须保留）

`docs/audit-platform.md:134-152` 与 `index.html` 显示当前 UI 已具备：

- 顶部「会话 / 请求」切换、全文搜索、主题切换、SSE 连接状态。
- 统计条（总数、成功/失败、P95、tokens）。
- 会话视图：左侧会话卡片（标题、轮次、成功/失败、tokens）；右侧会话概要 + 轮次时间线。
- 请求视图：扁平列表 + 状态 chip + 玩家/provider 筛选。
- 请求详情 5 个分区：Overview（含 trace 瀑布图）、Messages、Tools、Usage、Raw JSON。
- 深色/浅色主题（跟随系统 + 手动记忆）；窄屏 920px/620px 断点堆叠。
- SSE 增量刷新；同一 request 只渲染一次。

因此“换 UI”不是从零设计，而是**把已有信息架构迁移到更成熟的组件体系**。

### 1.3 关键代码事实

**会话键已经存在于 trace 中。** `services/agent/agent_core.py:138-146`：

```python
async with agent.run_stream_events(
    prompt,
    message_history=list(history),
    ...
    # 让 Logfire 的 trace 与宿主 response_id / 会话一一对应，便于审计。
    run_id=response_id or None,
    conversation_id=conversation_id or None,
    ...
)
```

Pydantic AI 2.77 的 instrumentation 会把 `conversation_id` 发成 `gen_ai.conversation.id`；本地 venv 的 `pydantic_ai/_instrumentation.py:47` 与 `capabilities/instrumentation.py:306` 可验证。审计映射层已经在用：

`tools/audit/span_mapping.py:6-7`、`:238-240`：

```python
- ``invoke_agent <agent>``：每次 run 的根 span。属性含
  ``gen_ai.agent.call.id``（= 宿主 response_id）、``gen_ai.conversation.id``、...
...
"conversation": _attribute_text(attrs, "gen_ai.conversation.id"),
```

**玩家名不是标准 `user.id`。** 它是根 span 的 `metadata` JSON：

`tools/audit/span_mapping.py:166-169`：

```python
def _player(attrs: dict[str, Any]) -> str | None:
    metadata = _metadata(attrs)
    players = metadata.get("player_name") or metadata.get("player")
    return str(players) if players else None
```

对 OpenObserve/Phoenix/Langfuse 等外部 UI：**会话分组通常不需要适配**（`gen_ai.conversation.id` 已存在）；但“按玩家显示/筛选”需要把 `metadata.player_name` 复制成 `user.id` / `enduser.id` 之类的标准属性（S 工作量）。

**stdlib server 目前只返回 `/`，不服务静态资源。** `tools/audit/server.py:187-189`：

```python
if path in ("/", "/index.html"):
    self._send(200, _index_html().encode("utf-8"), "text/html; charset=utf-8")
    return
```

所以：
- 单文件构建（所有 JS/CSS 内联）→ 无需改 `server.py`。
- 多文件 SPA（`/assets/*.js`）→ 需要给 stdlib server 加静态文件路由，或继续用单文件构建。

**SSE 已经是现成的实时通道。** `server.py:247-255` + `:300-330`；前端 `index.html:1573-1590` 使用 `EventSource`。新 UI 直接复用，不需要引入 WebSocket。

**PRD 的硬冲突。** `prd.md:154`：

> 不引入 Web 框架；审计前端继续使用 stdlib HTTP + 单页静态文件。

本文件推荐的 Ant Design/OpenObserve 等方案都要求修改这一条。若 Owner 不接受修改，则只能做 vanilla/HTMX + CSS 框架级别的改进，无法采用成熟组件库或成熟产品。

---

## 2. 候选总览（版本、许可证、活跃度）

> star 数为 GitHub API 2026-12-05/06 返回值；release 为 GitHub latest release；npm 版本为 registry latest。

### A. 可自托管的成熟观测 / trace UI

| 产品 | 维护方 | Star | License | 最新版本（日期） | 一句话 |
|---|---|---:|---|---|---|
| Grafana + Tempo | Grafana Labs | 78,465 / 5,611 | AGPL-3.0 | Grafana 13.3.2（2026-11-24）；Tempo 3.1.1（2026-10-21） | 通用观测平台；Tempo 只是后端，UI 在 Grafana；无 LLM 会话视图 |
| Jaeger | CNCF / jaegertracing | 23,485 | Apache-2.0 | v2.23.0（2026-11-05） | 单二进制 + Badger 本地存储；trace UI 成熟；会话视图 PR 未合并 |
| SigNoz | SigNoz Inc. | 32,790 | MIT core + `ee/` 商业 | v0.153.0（2026-12-02） | OTel 原生全栈；ClickHouse + Postgres + Keeper；AI Observability 可用但偏重 |
| Uptrace | Uptrace | 4,319 | AGPL-3.0 | v2.2.0-rc.1（2026-12-02） | 单二进制 + ClickHouse + Postgres + Redis；trace-centric |
| Langfuse | Langfuse | 38,238 | MIT core + `/ee` 商业 | v4.94.0（2026-12-04） | LLM 专用；Sessions/Traces/Generations 很强；7 个容器、16 GiB 推荐 |
| Arize Phoenix | Arize AI | 12,550 | Elastic License 2.0 | v22.1.0（2026-11-26） | 单容器 + SQLite 默认；Sessions 是 chatbot-like UI；LLM 专用 |
| **OpenObserve** | OpenObserve | 23,299 | AGPL-3.0 | v1.2.0（2026-11-24） | 单二进制 + 本地 SQLite/磁盘；开源版自带 LLM Sessions |
| Logfire | Pydantic | 4,577（SDK repo） | SDK MIT；自托管 Enterprise 商业 | SDK v6.1.0（2026-11-30） | 已集成；Agents > Runs 按 conversation 分组；云/企业自托管 |
| OTel Collector | OpenTelemetry | 7,833 | Apache-2.0 | v0.166.0（2026-11-23） | 只是管道，没有 UI |
| otel-desktop-viewer | CtrlSpice | 1,367 | Apache-2.0 | v0.9.1（2026-12-04） | 单二进制桌面 trace/metrics/logs 查看器；DuckDB；无会话优先 |

### B. 前端组件库 / 应用框架（自定义 UI）

| 方案 | Star | License | 最新版本 | 适合度 |
|---|---:|---|---|---|
| React + **Ant Design** | 100,500 | MIT | 6.7.2（2026-11-23） | 最稳；中文 locale、暗色算法、Table virtual、Timeline/Drawer/Tabs |
| **Arco Design** | 5,783 | MIT | 2.66.19（2026-11-26） | 字节系；中文文档/locale 好；生态小于 antd |
| **Element Plus** | 27,890 | MIT | 2.14.9（2026-11-27） | Vue 3；中文生态强；需换框架 |
| **shadcn/ui** + TanStack | 130,015 / 28,717 / 7,230 | MIT | shadcn CLI 4.24.1；Table 9.3.1；Virtual 3.14.32 | 视觉最可控；需要自己组装；无内置 i18n |
| **SvelteKit** + shadcn-svelte | 20,939 / 9,274 | MIT | 3.5.0 / 1.8.2 | 现代、包小；生态/企业表格较弱；SvelteKit 3 新 major |
| **AG Grid** | 15,707 | MIT community + 商业 enterprise | 36.3.0（2026-11-04） | 只解决表格；虚拟化强；不是完整 UI |
| **DataTables** | 7,387 | MIT | datatables.net 3.1.6 | jQuery 时代；主源码已迁 `DataTablesSrc`；不推荐新项目 |
| **htmx** | 49,672 | 0BSD | 2.0.11 stable；4.0.2 `next` | 保持 stdlib + server-rendered；UX 提升有限 |
| **Streamlit** | 46,639 | Apache-2.0 | 1.68.0（2026-12-01） | Python 快速 dashboard；rerun 模型不适合三栏审计 UI |
| **Gradio** | 44,243 | Apache-2.0 | 6.33.0（2026-12-01） | demo 导向；不适合 |
| Bootstrap / Pico CSS | — | MIT | — | 可与 htmx/vanilla 搭配，纯 CSS 提升 |

### C. 可嵌入的 trace viewer / 组件

| 方案 | License | 版本 | 结论 |
|---|---|---|---|
| Jaeger UI embedded mode | Apache-2.0 | v2.23.0 | `?uiEmbed=v0` 可 iframe 嵌入 Search/Trace 页；无会话视图 |
| Perfetto UI iframe | Apache-2.0 | v59.1（2026-10-27） | 可通过 `postMessage` 嵌入 trace；系统 profiling 语义，不适合 LLM 审计 |
| otel-desktop-viewer | Apache-2.0 | v0.9.1 | 单二进制本地查看器；不是 Web 组件，也不是会话优先 |
| 独立“trace waterfall React 组件” | — | — | 未发现值得直接采用的维护型包；Jaeger UI 未发布为可复用 npm 包 |

---

## 3. 逐项评估

### 3.1 Grafana + Tempo / Jaeger data source

**是什么**：Grafana 是通用可视化平台；Tempo 是 trace 后端，没有独立 UI，查询通过 Grafana + TraceQL。Grafana 也有 Jaeger data source，可接 Jaeger。

**自托管足迹**：Tempo 可 monolithic + local filesystem；Grafana 单容器；通常还要 Collector/Alloy。两者都是 AGPL-3.0。Grafana 自带登录/用户体系；Tempo 文档明确“不自带认证层”，需要反代。

**如何消费数据**：原生 OTLP 写入 Tempo；或 Grafana SQLite 社区插件直接读 `requests` 表。后者是社区插件，不是官方数据源，且只能做表格/面板，不能做会话时间线。

**会话优先 UX**：弱。TraceQL 可以按 tag 搜 `gen_ai.conversation.id`，但没有“会话列表 → 轮次时间线”的产品化视图；需要自己搭 dashboard/panel。CJK 内容可显示；UI 主要英文；暗色可用；窄屏一般。

**迁移成本**：M/L。要部署 Tempo + Grafana，写 provisioning/dashboard；仍然要自定义会话视图。

**风险**：AGPL；Tempo 无内置认证；版本迭代快（Grafana 13、Tempo 3）；没有 LLM 消息/工具语义渲染。

**结论**：不推荐作为本仓库默认。适合已经有 Grafana 的团队做“原始 trace 深挖”，不适合 R6 的会话优先 UX。

来源：<https://grafana.com/docs/tempo/latest/>；<https://grafana.com/docs/tempo/latest/set-up-for-tracing/setup-tempo/deploy/locally/>；<https://grafana.com/grafana/plugins/frser-sqlite-datasource/>；GitHub API `grafana/grafana`、`grafana/tempo`。

### 3.2 Jaeger（standalone / all-in-one）

**是什么**：CNCF 分布式 tracing 平台；v2 基于 OTel Collector，单二进制/容器，支持 all-in-one、collector、query、ingester 角色。

**自托管足迹**：单二进制；本地持久化可用 Badger（嵌入式 KV，单节点；all-in-one 或 remote storage 才能同时被 collector/query 访问）；也支持 Cassandra/ES/OpenSearch/ClickHouse（实验）。无内置认证。UI 可配置主题；`themes.enabled` 支持明暗；`?uiEmbed=v0` 支持 Search/Trace 页嵌入，并可通过 config 禁用文件上传/JSON view/新页面，适合 iframe。

**如何消费数据**：原生 OTLP（4317/4318）。不需要 SQLite 适配；但要双写一份到 Jaeger/Badger。

**会话优先 UX**：**弱且短期不会改善**。Jaeger issue #8541 提出按 `gen_ai.conversation.id` 分组多轮 trace；2026-11-24 开了 UI-only PR `jaeger-ui#4836`（`/conversation/:id`），但截至 2026-12-02 **PR 状态 closed、merged=false**；v2.23.0 不包含该视图。当前只能按 tag 搜 trace，手动逐条打开。CJK 内容可显示；UI 英文；暗色可配；窄屏一般。

**迁移成本**：S/M。单二进制 + OTLP exporter + 配置；但会话列表/时间线仍要自己做，或者继续用现有 UI 的 `/api/sessions` 做外壳 + iframe Jaeger trace 页（混合方案）。

**风险**：Badger 单节点；无认证；无 LLM 消息语义；会话视图未落地；双存储。

**结论**：如果只需要“成熟的 trace 瀑布图”，Jaeger 是低运维选择；但它不解决用户当前“会话视图难用”的核心问题。可作为可选 trace 深挖后端，不作为默认 UI。

来源：<https://www.jaegertracing.io/docs/2.23/deployment/>；<https://www.jaegertracing.io/docs/2.23/storage/badger/>；<https://www.jaegertracing.io/docs/2.23/deployment/frontend-ui/>；<https://github.com/jaegertracing/jaeger/issues/8541>；<https://github.com/jaegertracing/jaeger-ui/pull/4836>。

### 3.3 SigNoz

**是什么**：OTel 原生全栈观测平台（traces/metrics/logs/exceptions/AI observability），UI 成熟。

**自托管足迹**：重。Docker standalone 至少需要 ClickHouse、ClickHouse Keeper、Postgres、SigNoz Collector、SigNoz 服务；官方要求 Docker ≥4 GB 内存；UI 端口 8080，OTLP 4317/4318。版本仍是 `0.153.0`（0.x），迭代快。

**如何消费数据**：原生 OTLP；AI Observability 文档要求自定义 collector 时加 `signozspanmapper` / `signozllmpricing` processors。会话/agent 视图按 `gen_ai.conversation.id` 关联。

**会话优先 UX**：中上。SigNoz AI Observability 提供 agent run/conversation 视图，能把输入输出、工具、服务/基础设施放在一起；但整体是“全栈观测”产品，不是专门为“玩家+conversation 的聊天审计”设计。CJK 内容可显示；UI 英文；暗色可用；桌面优先。

**迁移成本**：M/L。部署 5+ 服务、配置 collector processors、设置 org/auth；仍可能需要自定义 dashboard 才能完全匹配 R6。

**风险**：重依赖/内存；0.x churn；MIT core + ee 边界；多租户/auth 复杂度；对单人本地游戏服务器过重。

**结论**：如果团队本来就想上 SigNoz 做全栈观测，可以顺带用 AI Observability；否则不推荐为本地审计单独引入。

来源：<https://signoz.io/docs/install/docker/>；<https://signoz.io/docs/ai-observability/>；<https://signoz.io/blog/introducing-ai-observability/>；GitHub API `SigNoz/signoz`。

### 3.4 Uptrace

**是什么**：开源 APM，OTel traces/metrics/logs。

**自托管足迹**：Uptrace 单二进制 + **ClickHouse + PostgreSQL + Redis** 三个依赖；官方给的规模起点很高（30 TB spans/logs 约 24 vCPU/48 GB RAM/1 TB SSD）。AGPL-3.0。最新 release 是 `v2.2.0-rc.1`（预发布）。

**如何消费数据**：原生 OTLP。

**会话优先 UX**：弱。Trace-centric，没有 LLM 会话/消息渲染。CJK 内容可显示；UI 英文；暗色；桌面优先。

**迁移成本**：M/L；重运维。

**风险**：依赖多；RC 版本；AGPL；对本地单人使用过重。

**结论**：不推荐。

来源：<https://uptrace.dev/get/hosted>；GitHub API `uptrace/uptrace`。

### 3.5 Langfuse

**是什么**：LLM 专用可观测平台（traces、sessions、generations、prompts、evals、AI gateway）。

**自托管足迹**：重。官方 docker-compose 包含 `langfuse-web`、`langfuse-worker`、`langfuse-ai-gateway`、ClickHouse、MinIO、Redis、Postgres；官方建议至少 **4 cores / 16 GiB / 100 GiB disk**。需要登录/项目 API key。MIT core；`/ee` 目录为商业功能，可选 license key。

**如何消费数据**：原生 OTLP `/api/public/otel`；OTel 属性映射明确支持 `langfuse.session.id`、`session.id`、`gen_ai.conversation.id` → `sessionId`。Pydantic AI 已发 `gen_ai.conversation.id`，因此会话分组基本零适配；玩家名可加 `langfuse.user.id` / `user.id`。

**会话优先 UX**：很强。Sessions 把同一 `sessionId` 的 observations/traces 分组；trace detail 有 generations/tools/usage；暗色模式有；CJK 内容可显示（UI 英文）；桌面优先。对 LLM 场景的产品化程度最高。

**迁移成本**：M。接 OTLP + 建 project + 运维 6 个服务；不改现有代码即可双写。

**风险**：16 GiB 推荐对本地游戏机太重；7 容器升级/备份复杂；auth/账号；MIT/EE 边界；数据双写；UI 英文。

**结论**：如果目标是“最成熟的 LLM 会话审计 UI”且能接受重运维，Langfuse 是第一梯队；对本仓库默认路径过重。

来源：<https://langfuse.com/docs/observability/features/sessions>；<https://langfuse.com/integrations/native/opentelemetry>；<https://langfuse.com/self-hosting/deployment/docker-compose>；<https://langfuse.com/pricing-self-host>；GitHub API `langfuse/langfuse`。

### 3.6 Arize Phoenix

**是什么**：Arize 的 LLM observability/eval 平台，开源可自托管。

**自托管足迹**：轻。单容器 `arizephoenix/phoenix`，UI + OTLP HTTP 6006，gRPC 4317；默认 SQLite（临时目录，需设 `PHOENIX_WORKING_DIR` 持久化），可选 Postgres。无内置多用户 auth（默认单实例）。License 是 **Elastic License 2.0**（source-available，非 OSI；禁止作为托管服务转售）。

**如何消费数据**：原生 OTLP；Sessions 需要 `session.id` 属性。Pydantic AI 发的是 `gen_ai.conversation.id`，需要加一个 transform（把 `gen_ai.conversation.id` 复制到 `session.id`）；玩家名加 `user.id`。OpenInference/OTel GenAI spans 都能显示。

**会话优先 UX**：很强且非常贴合“一轮一个 trace”。官方描述：Sessions 可以“Track the entire history of a conversation in a single thread”“View conversations in a chatbot-like UI showing inputs and outputs of each turn”“Search through sessions”“Track token usage and latency per conversation”。UI 有 Sessions tab；trace detail 有 spans。CJK 内容可显示；UI 英文；暗色/窄屏未在自托管文档中明确，需实测。

**迁移成本**：S/M。起容器 + OTLP exporter + 两个属性 transform；比 Langfuse 轻很多。

**风险**：ELv2（不是 OSI；自托管 OK，但不能拿它做托管服务）；会话键需要 `session.id` 适配；SQLite 默认临时目录；无 auth；UI 桌面优先；品牌是 Arize。

**结论**：**“成熟产品 + 轻足迹”的最佳 LLM 专用备选**。如果不想自建前端、又不想上 Langfuse 的 7 容器，Phoenix 是首选之一；但 OpenObserve 在“单二进制 + 开源版会话视图 + 不需要额外 session.id 适配”上更贴合本仓库。

来源：<https://arize.com/docs/phoenix/tracing/llm-traces/sessions>；<https://arize.com/docs/phoenix/tracing/how-to-tracing/setup-tracing/setup-sessions>；<https://arize.com/docs/phoenix/self-hosting/configuration>；<https://arize.com/docs/phoenix/self-hosting/license>；GitHub API `Arize-ai/phoenix`。

### 3.7 OpenObserve（本文件新增的“最佳成熟产品”候选）

**是什么**：Rust 实现的 OTel 原生观测平台（logs/metrics/traces/RUM），单二进制，自带 UI；开源版包含 **AI Observability > Monitor > Sessions**。

**自托管足迹**：**最轻的成熟产品之一**。单二进制；单节点模式默认 **SQLite + 本地磁盘**（`ZO_LOCAL_MODE=true` 默认）；Docker 只需一个容器 + `-v data:/data -p 5080:5080`；首次启动设置 root email/password。社区讨论中简单场景内存约 1 GiB（非官方 sizing）。AGPL-3.0。需要登录；UI 英文；管理设置提供 light/dark 主题颜色（具体用户切换需实测）；窄屏桌面优先。

**如何消费数据**：原生 OTLP：
- HTTP：`POST /api/{organization}/v1/traces`（也支持 `/traces`、`/otel/v1/traces`）；OTLP/HTTP exporter 指向 `http://127.0.0.1:5080/api/default` 即可。
- gRPC：默认 5081，带 `organization` / `stream-name` header。
- 认证：`Authorization: Basic base64(userid:password)`；root 账号即可。

**会话优先 UX**：**非常贴合 R6**。官方文档（2026-11-06 更新）明确：
- Sessions 页在 **All editions**；`gen_ai.conversation.id` / `session.id` / `ai.telemetry.metadata.sessionId` / Langfuse session metadata 都能作为 session key。
- 列表列：User、First message、Turns、Duration、Tokens、Cost、Status、Last activity、Session ID；按 Last activity 倒序；可按 user/message 搜索。
- Session Detail：Turns/Errors/Duration/Cost/Tokens/Cache Impact tiles；Session Ribbon（每 turn 一根 bar，可切 cost/latency/tokens，点击跳转）；Conversation 视图（每轮 user/assistant；Collapsed 可展开 LLM calls、tool calls、View Trace；Pretty 全对话；可按 status/model 过滤）；侧栏 Tool Hotspots / Cost Hotspots / Slowest Turns。
- Trace 页：Waterfall、Trace Graph、Flame Graph；含 LLM span 的 trace 还有 DAG/Thread tabs。
- 这几乎就是 `design.md:324-333` 描述的目标，只是换成了成熟产品。

**迁移成本**：S（接入 1–2 天）+ 运维。加一个 OTLP exporter（或让 OpenTelemetry Collector 转发），把 `metadata.player_name` 映射到 `user.id`；`gen_ai.conversation.id` 已经存在。可选：保留 SQLite 作为本地原始归档/回退；`/api/sessions` 可保留给旧 UI 或作为 fallback。

**风险**：AGPL-3.0（自托管内部使用没问题；若随产品分发/修改需评估义务）；需要第二个服务 + 登录 + 端口 5080；UI 英文；桌面优先；Sessions 的 User 列需要补 `user.id`；live 更新是查询/刷新式，未查到 trace sessions 的 SSE push 文档；品牌是 OpenObserve；数据双写（SQLite + OpenObserve）或迁移。

**结论**：**“adopt a mature product”首选**。如果 Owner 接受新增一个本地服务，OpenObserve 能以最小前端工作量拿到完整的会话优先 UX，且比 SigNoz/Uptrace/Langfuse 轻得多。它比 Phoenix 更适合“零适配”（直接用 `gen_ai.conversation.id`）且开源版就有 Sessions；比 Jaeger 多了会话视图。

来源：<https://openobserve.ai/docs/integration/ai/llm-monitoring/>；<https://openobserve.ai/docs/reference/api/ingestion/traces/otlp/>；<https://openobserve.ai/docs/ingestion/traces/>；<https://openobserve.ai/docs/architecture/>；<https://openobserve.ai/docs/getting-started/>；<https://openobserve.ai/docs/user-guide/account-administration/management/general-settings/>；GitHub API `openobserve/openobserve`。

### 3.8 Pydantic Logfire（already integrated）

**是什么**：Pydantic 的 AI observability 平台；本仓库已经通过 `logfire.configure` + `instrument_pydantic_ai` 接入。

**自托管足迹**：云版零运维；自托管是 **Enterprise**，官方 Helm chart + Kubernetes + Postgres（3 个库）+ S3 兼容对象存储 + Redis + Dex SSO；私有镜像/商业条款；官方明确“没有受支持的 cloud → self-hosted 数据迁移”。SDK MIT；自托管商业。

**如何消费数据**：原生 OTel/Logfire；Pydantic AI 已发 `gen_ai.conversation.id`；Agents > Runs 表按 conversation chip 分组，run detail 有 Summary/Tools/Messages/Trace；Live view 实时。**零代码**：设置 `LOGFIRE_TOKEN`、`send_to_logfire=always` 即可。

**会话优先 UX**：强但不是“会话列表+时间线”的独立页面；它用 Runs 表 + conversation chip 过滤表达会话。对“排查一次 run”非常好；对“按玩家/会话浏览多轮”略弱于 OpenObserve/Phoenix/Langfuse。

**迁移成本**：S（0.5–1 天配置）。不需要新 UI、不需要新服务。

**风险**：非企业版只能上云，数据离开本机，违背“默认本地离线”；自托管 Enterprise 需要 K8s/Postgres/S3/Redis/Dex，远超本地游戏机；无 cloud→self-host 迁移；品牌/Pydantic 账号。

**结论**：**“already integrated / zero-code”最佳**。如果用户已有 `LOGFIRE_TOKEN` 且接受云端，这是立刻可用的最佳体验；不能作为默认本地方案。

来源：<https://pydantic.dev/docs/logfire/observe/agents/>；<https://pydantic.dev/docs/logfire/deploy/self-hosted-deployment/overview/>；<https://pydantic.dev/docs/logfire/observe/live/>；`config/observability.py:105-121`。

### 3.9 OTel Collector

**是什么**：厂商中立的 OTel 采集/处理/导出管道。

**结论**：没有 UI；只作为“把同一份 span 同时写给 SQLite exporter 和 OpenObserve/Phoenix/Jaeger/Tempo”的 plumbing。若采用外部后端，推荐用 Collector 或直接在 Python 里加第二个 SpanExporter，避免改业务。

来源：<https://opentelemetry.io/docs/collector/>；GitHub API `open-telemetry/opentelemetry-collector`。

### 3.10 otel-desktop-viewer

**是什么**：单二进制本地 OTel 查看器，打包 OTel Collector + DuckDB + 桌面 UI + 可查询 CLI；支持 traces/metrics/logs；v0.9.1（2026-12-04），Apache-2.0。

**自托管足迹**：桌面安装包（macOS/Windows/Linux AppImage）、Docker、Go install；Linux 需要 glibc 2.39+；DuckDB 静态链接。端口 8000/4317/4318。

**如何消费数据**：原生 OTLP；本地存储。

**会话优先 UX**：弱/中。它是通用 trace 查看器，不是 LLM 会话产品；没有 `gen_ai.conversation.id` 会话列表。适合“本机快速看 trace”，不适合作为审计主 UI。

**迁移成本**：S（运行 + OTLP 双写），但解决不了会话 UX。

**结论**：可作为开发期 companion，不推荐为主方案。

来源：<https://github.com/CtrlSpice/otel-desktop-viewer>；GitHub API `CtrlSpice/otel-desktop-viewer`。

### 3.11 React + Ant Design

**是什么**：企业级 React 组件库；MIT；v6.7.2。

**适配点**：
- 中文：`ConfigProvider locale={zhCN}`，官方支持 `zh_CN` / `zh_HK` / `zh_TW`。
- 暗色：`theme.darkAlgorithm` / `theme.defaultAlgorithm`，可运行时切换。
- 表格：`Table` 支持 `virtual` 虚拟滚动（需同时设置 `scroll.x`/`scroll.y` 为 number）。
- 布局/详情：`Layout`、`Sider`、`Drawer`、`Tabs`、`Descriptions`、`Timeline`、`Statistic`、`Tag`、`Segmented`、`Empty`、`Skeleton`、`Flex`/`Grid`。
- 构建：官方有 Vite 指南；配合 `vite-plugin-singlefile`（2.3.4，MIT）把所有 JS/CSS 内联成一个 HTML。
- 运行时：仍由 stdlib `server.py` 返回同一个 `index.html`，无需新增静态路由。
- 离线：所有依赖打包进 HTML，无 CDN。

**迁移成本**：M（约 3–6 个开发日；含 1,671 行 UI 的组件化、瀑布图移植、SSE 接线、测试）。如果要求高保真设计/移动端打磨，偏 L（5–8 天）。

**风险**：Ant Design v6 仍是活跃 major（6.7.2），需要锁版本；bundle 较大（本地可接受）；CSS-in-JS/主题 token 学习成本；React 19 兼容性在脚手架时确认（antd 6 官方 Vite 指南为准，必要时锁 React 18/19）。

**结论**：**“keep it local and simple”首选**。它不引入新服务、不改变 Python API、不改变 SQLite；只替换前端实现，且单文件构建满足“单页静态文件”的字面要求。唯一要改的是 PRD 的“不引入 Web 框架”。

来源：<https://ant.design/docs/react/i18n>；<https://ant.design/docs/react/customize-theme>；<https://ant.design/components/table>；<https://ant.design/docs/react/use-with-vite>；<https://www.npmjs.com/package/vite-plugin-singlefile>；GitHub API `ant-design/ant-design`。

### 3.12 Arco Design / Element Plus

**Arco Design**：字节跳动 React 组件库；MIT；2.66.19；中文文档/locale 好，Table/Timeline/Dark theme 齐全；star 5,783，生态明显小于 antd。适合“想要中文优先、又不想用 antd”的团队；迁移成本 M。

**Element Plus**：Vue 3 组件库；MIT；2.14.9；中文生态强、Table/Timeline/Dark 齐全；star 27,890。若团队更熟 Vue，可作为等价选择；迁移成本 M（需要 Vue 技术栈）。

**结论**：两者都能达到 Ant Design 80–90% 的效果；Ant Design 在生态、企业表格、文档与招聘面上更稳，默认推荐 antd。

来源：<https://arco.design/>；<https://element-plus.org/>；GitHub API `arco-design/arco-design`、`element-plus/element-plus`。

### 3.13 shadcn/ui + TanStack Table/Virtual

**是什么**：shadcn/ui 不是依赖包，而是“把组件源码复制进仓库”的组件集合；基于 Tailwind，MIT；CLI 4.24.1。TanStack Table 9.3.1 / Virtual 3.14.32 是 headless 表格/虚拟化，MIT。

**适配点**：视觉最可控、最容易做出“不像后台模板”的审计 UI；暗色/响应式需自己用 Tailwind 设计；中文需要自己做 i18n（没有 antd 那种 locale 包）；Table/Timeline/Drawer 需要组装（Table 用 TanStack，Timeline 自己写）。
**迁移成本**：M/L（6–9 天；设计+组装更多）。
**风险**：组件是“你的代码”，升级靠手动 diff；Tailwind 配置；无内置中文 locale；需要更多前端设计判断。
**结论**：如果目标是有强烈品牌感、愿意投入设计，shadcn 是最佳“自定义外观”方案；如果目标是快速、稳、中文友好，Ant Design 更合适。

来源：<https://ui.shadcn.com/>；<https://tanstack.com/table>；<https://tanstack.com/virtual>；GitHub API `shadcn-ui/ui`、`TanStack/table`、`TanStack/virtual`。

### 3.14 SvelteKit + shadcn-svelte

**是什么**：SvelteKit 3.5.0（MIT），shadcn-svelte 1.8.2（MIT）。包小、开发体验好。
**适配点**：SSR/路由强；但本项目只需要一个本地 SPA，SSR 收益低；企业表格/时间线生态弱于 React；SvelteKit 3 是新 major，churn 风险。
**迁移成本**：L（新技术栈 + 组件组装）。
**结论**：除非团队明确想用 Svelte，否则不推荐。

来源：<https://svelte.dev/docs/kit>；<https://shadcn-svelte.com/>；GitHub API `sveltejs/kit`、`huntabyte/shadcn-svelte`。

### 3.15 AG Grid / DataTables

**AG Grid**：36.3.0；community MIT，enterprise 商业。虚拟化、排序、筛选、服务端行模型很强；中文内容没问题；但只解决“表格”，会话时间线、trace 瀑布、消息/工具详情仍要自己写。对本项目属于“过度选型”。
**DataTables**：datatables.net 3.1.6，MIT；jQuery 插件；服务端处理成熟；但 UI 风格偏旧，主源码仓库已迁 `DataTablesSrc`，legacy repo 容易混淆。不推荐新项目。

**结论**：Ant Design `Table virtual` 已足够本地审计的数据量；不需要 AG Grid/DataTables。

来源：<https://www.ag-grid.com/>；<https://datatables.net/>；<https://github.com/DataTables/DataTablesSrc>；GitHub API `ag-grid/ag-grid`、`DataTables/DataTables`。

### 3.16 htmx（+ Bootstrap/Pico）

**是什么**：htmx 2.0.11 stable / 4.0.2 `next`，0BSD；通过 HTML 属性做 AJAX/SSE，服务器返回 HTML 片段。SSE 扩展 `htmx-ext-sse` 可直接接现有 `/api/events`。

**适配点**：
- 继续保持 stdlib `server.py`，不需要 Node 构建。
- 需要把 `index.html` 改成模板 + 若干 HTML 片段端点（会话列表、会话详情、请求详情、轮次行），并引入模板引擎（Jinja2，BSD）或手写模板。
- 可搭配 Bootstrap 5.3 / Pico CSS（MIT）提升视觉。
- 运行时仍可“无构建”，离线把 htmx/扩展/CSS 放本地 static。

**会话优先 UX**：可以做到“服务端渲染的会话列表 + 轮次时间线”，但富交互（多 tab 详情、即时筛选、瀑布图、SSE 局部刷新）会比 React 更笨重；UX 上限低于组件库。
**迁移成本**：M（3–5 天；模板 + 片段端点 + CSS）。
**风险**：htmx 4 仍是 npm `next`（官方主站仍 2.0.11），不要在生产默认用 4；需要更多服务端模板代码；不是完整组件体系；复杂状态仍要 vanilla JS。
**结论**：如果“绝不引入前端构建/框架”是硬约束，htmx 是最合理的折中；但它不能像 Ant Design 那样实质提升表格/详情/主题的成熟度。

来源：<https://htmx.org/extensions/sse/>；<https://four.htmx.org/docs>；<https://www.npmjs.com/package/htmx.org>；GitHub API `bigskysoftware/htmx`。

### 3.17 Streamlit / Gradio

**Streamlit** 1.68.0（Apache-2.0）：Python 原生、快速做 dashboard；但脚本 rerun 模型、路由/深链弱、复杂三栏状态和 SSE 控制不便；自定义 CSS 有上限。适合一次性分析页，不适合长期审计产品。
**Gradio** 6.33.0（Apache-2.0）：demo/模型展示导向；多页面、权限、精细布局都不如前端框架。
**迁移成本**：S/M（1–3 天原型）。
**结论**：可用于快速验证“会话列表 + 轮次”想法，不作为最终 UI。

来源：<https://streamlit.io/>；<https://www.gradio.app/>；GitHub API `streamlit/streamlit`、`gradio-app/gradio`。

### 3.18 Jaeger UI embedded / Perfetto / 独立 waterfall 组件

- **Jaeger UI embedded**：`?uiEmbed=v0` 可把 Search/Trace 页嵌进现有 shell；适合“保留 `/api/sessions` 外壳 + iframe trace 详情”的混合方案。但没有会话视图，且要双写 Jaeger 存储。
- **Perfetto**：官方支持 iframe + `postMessage` 嵌入 trace；但输入是 Perfetto trace/JSON，语义是系统 profiling，不适合 LLM messages/tools/session；自托管 UI 也重。
- **独立 waterfall 组件**：没有找到维护良好、直接可用的“React/Vue trace waterfall”包；Jaeger UI 没有作为 npm 包发布（`@jaegertracing/jaeger-ui` 在 npm 不存在/不可用）。实际团队通常自己写（当前 `index.html:1293-1369` 已有实现，可移植）。

**结论**：嵌入 Jaeger/Perfetto 只能解决“瀑布图”，不能解决会话优先 UX；不建议作为主方案。

来源：<https://www.jaegertracing.io/docs/2.23/deployment/frontend-ui/>；<https://perfetto.dev/docs/visualization/embedding-the-ui>；<https://perfetto.dev/docs/visualization/embedding-api-reference>。

---

## 4. 决策矩阵

> 评分为 1–5 的判断分（5 最好），权重合计 100。分数是决策辅助，不是 benchmark；“迁移成本”分数越高表示越省事。

| 方案 | 本地/离线 (20) | 会话优先 UX (25) | 请求/trace 详情 (15) | CJK/主题/窄屏 (15) | 运维足迹 (10) | 迁移省事 (10) | License/品牌 (5) | 加权分 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **React + Ant Design（单文件构建）** | 5 | 5 | 5 | 5 | 5 | 3 | 5 | **4.80** |
| Arco Design | 5 | 5 | 5 | 4 | 5 | 3 | 5 | 4.70 |
| Element Plus | 5 | 5 | 5 | 4 | 5 | 3 | 5 | 4.70 |
| shadcn/ui + TanStack | 5 | 5 | 5 | 4 | 5 | 2 | 5 | 4.55 |
| **OpenObserve** | 5 | 5 | 4 | 3 | 4 | 5 | 3 | **4.35** |
| htmx (+ Bootstrap/Pico) | 5 | 4 | 4 | 4 | 5 | 3 | 5 | 4.25 |
| **Phoenix** | 5 | 5 | 4 | 3 | 4 | 4 | 2 | **4.20** |
| Langfuse | 5 | 5 | 5 | 3 | 1 | 3 | 4 | 4.05 |
| Logfire | 1 | 5 | 5 | 3 | 5 | 5 | 3 | 3.85 |
| Jaeger | 5 | 2 | 4 | 3 | 5 | 5 | 5 | 3.80 |
| otel-desktop-viewer | 5 | 2 | 4 | 3 | 5 | 5 | 5 | 3.80 |
| SigNoz | 5 | 4 | 4 | 3 | 1 | 2 | 4 | 3.55 |
| Streamlit/Gradio | 5 | 2 | 2 | 3 | 5 | 4 | 5 | 3.40 |
| Grafana + Tempo | 5 | 1 | 4 | 3 | 3 | 3 | 3 | 3.05 |
| Perfetto | 5 | 1 | 2 | 3 | 4 | 3 | 5 | 2.95 |
| Uptrace | 5 | 1 | 3 | 3 | 1 | 2 | 3 | 2.60 |

**解读**：
- 自定义前端（Ant Design/Arco/Element/shadcn）分数最高，因为它们能精确满足 R6，且不增加运行时服务。
- OpenObserve 是成熟产品里最高，因为开源版 Sessions + 单二进制 + 本地 SQLite/磁盘 + 直接吃 `gen_ai.conversation.id`。
- Phoenix 紧随其后，但需要 `session.id` 适配、ELv2、SQLite 临时目录；Light 但不如 OpenObserve 贴合。
- Langfuse 的 UX 分最高，但运维分极低；适合已有团队基础设施，不适合本地游戏机。
- Jaeger/Grafana/Tempo/SigNoz/Uptrace 的会话 UX 或运维分拖累明显。

---

## 5. Shortlist

### 5.1 Best “keep it local and simple”

**React + Ant Design，Vite 单文件构建，继续由 stdlib server 服务。**

理由：
- 不新增运行时服务；SQLite 和 `/api/*` 不变。
- Ant Design 提供中文 locale、暗色算法、虚拟表格、Timeline/Drawer/Tabs/Descriptions，正好覆盖当前 UI 的所有分区。
- 单文件构建保持“一个 HTML 由 `server.py` 返回”的现有部署形态，运行时不需要 Node。
- 迁移风险可控：API 已验证，UI 信息架构已存在，主要是组件化重写。

次选：
- **shadcn/ui + TanStack**：如果更重视视觉差异化、愿意多花 2–3 天。
- **htmx + Bootstrap/Pico**：如果“绝不引入前端框架/构建”是硬约束；但 UX 上限较低。
- **Arco/Element Plus**：如果团队已有对应技术栈偏好。

### 5.2 Best “adopt a mature product”

**OpenObserve（开源版）**，Phoenix 为次选。

理由：
- OpenObserve 开源版就有 Sessions（All editions），按 `gen_ai.conversation.id` 分组，带 turn 时间线、tool calls、View Trace、token/cost/status；这几乎逐条对应 R6。
- 单二进制 + 默认 SQLite/本地磁盘 + 原生 OTLP；比 SigNoz/Uptrace/Langfuse 轻得多。
- Pydantic AI 已经发 `gen_ai.conversation.id`，会话分组零适配；只需把 `metadata.player_name` 补成 `user.id`。
- 代价：新增 1 个本地服务、登录、AGPL、UI 英文、数据双写。

次选 Phoenix：单容器/SQLite、Sessions chatbot-like UI；需要 `session.id` 适配 + ELv2。
不推荐 Grafana/Tempo、SigNoz、Uptrace、Langfuse 作为本仓库默认：运维/会话视图/许可证不匹配。

### 5.3 Best “already integrated”

**Logfire。**

理由：
- 仓库已经有 `setup_logfire` + Pydantic AI instrumentation。
- Pydantic AI 已发 `gen_ai.conversation.id`；Logfire Agents > Runs 按 conversation chip 分组，run 详情有 Summary/Tools/Messages/Trace。
- 零代码；只需 token。
- 但：非企业版只能上云；自托管是 Enterprise Helm/K8s，不符合默认本地离线。

---

## 6. 对本仓库的推荐（具体路径）

### 6.1 推荐决策

**修改 PRD Out of Scope，采用 React + Ant Design + Vite 单文件构建；保留 stdlib server、SQLite、`/api/sessions`、`/api/requests`、`/api/events`。** 同时把 **OpenObserve 作为可选 OTLP 后端**（配置开关），给“不想维护前端”的用户一条 turnkey 路径；Logfire 保持现状，作为有 token 用户的零代码选项。

### 6.2 为什么不是直接换 OpenObserve 作为默认

- 它会新增一个服务、登录、端口 5080、AGPL 合规面和数据双写；当前产品定位是“本地单机、`python cli.py serve --audit` 一条命令”。
- 现有 `/api/sessions` 和 SQLite 已经满足数据层；缺的是 UI，不是后端。
- Ant Design 方案把改动限制在前端源码 + 构建产物，运行时形态不变，回退容易（保留旧 `index.html` 一个版本即可）。

### 6.3 为什么不是 htmx/Streamlit

- htmx 能保持“无构建”，但需要新增模板端点和模板引擎，且复杂交互（多 tab、即时筛选、瀑布图、SSE 局部刷新）仍要写不少 JS；UX 提升不如 Ant Design 明显。
- Streamlit/Gradio 的 rerun/布局模型不适合三栏、深链、实时增量；只适合原型。

### 6.4 为什么必须改 Out of Scope

`prd.md:154` 的“ 不引入 Web 框架；审计前端继续使用 stdlib HTTP + 单页静态文件”与本推荐冲突。建议改成：

> 审计前端允许使用前端组件库与构建链；构建产物必须是可由 stdlib HTTP 直接服务的静态文件（优先单文件 `index.html`），运行时不得新增 Node 服务；默认仍由 `server.py` 提供 `/api/*` 与静态页。

这样既保留“本地 stdlib 默认”，又允许成熟组件库。

---

## 7. 迁移草图（Ant Design 方案）

### 7.1 目录

```text
tools/audit/
  static/
    index.html              # Vite + vite-plugin-singlefile 构建产物（提交）
  web/
    package.json
    pnpm-lock.yaml
    vite.config.ts
    tsconfig.json
    index.html              # Vite 模板
    src/
      main.tsx
      App.tsx
      api.ts                # fetch / SSE 封装
      theme.ts              # ConfigProvider theme + zhCN
      components/
        AppShell.tsx
        SessionList.tsx
        SessionDetail.tsx
        RequestList.tsx
        RequestDetail.tsx
        Waterfall.tsx
        Messages.tsx
        Tools.tsx
        Usage.tsx
        RawJson.tsx
      styles.css
```

### 7.2 构建

```json
{
  "scripts": {
    "dev": "vite",
    "build": "vite build"
  },
  "dependencies": {
    "react": "^19.3.1",
    "react-dom": "^19.3.1",
    "antd": "^6.7.2",
    "@ant-design/icons": "^6.3.4"
  },
  "devDependencies": {
    "vite": "^8.4.1",
    "@vitejs/plugin-react": "^6.3.1",
    "vite-plugin-singlefile": "^2.3.4",
    "typescript": "^7.0.2"
  }
}
```

`vite.config.ts` 关键：

```ts
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { viteSingleFile } from 'vite-plugin-singlefile';

export default defineConfig({
  plugins: [react(), viteSingleFile()],
  build: { outDir: '../static', emptyOutDir: false },
});
```

产物覆盖 `tools/audit/static/index.html`。`server.py` 不需要改；若以后不想单文件，再加 `/assets/*` 静态路由。

### 7.3 组件映射

| 当前实现 | 新实现 |
|---|---|
| 顶部 brand/live/view switch/search/theme (`index.html:482-507`) | `AppShell` + `Segmented` + `Input.Search` + `Switch`/theme toggle + `Badge` |
| 统计条 (`renderStats`) | `Statistic` + `Row/Col` |
| 会话列表 (`renderSessionList`) | `Table`（virtual）或 `List` + `Tag` + `Pagination` |
| 会话详情 + 轮次 (`renderSessionDetail:1075-1172`) | `Descriptions` + `Timeline`/`Table` + `Tag` + `Button` |
| 请求列表 (`renderList`) | `Table`（virtual）+ `Select` filters |
| 请求详情 tabs (`renderRequestDetail:1173-1236`) | `Tabs` + `Descriptions` + `Collapse` |
| 瀑布图 (`renderWaterfall:1293-1369`) | 移植为 `Waterfall.tsx`；保留按 operation 着色、点击展开 span attrs/events |
| Messages/Tools/Usage/Raw (`1370-1507`) | `Messages.tsx` / `Tools.tsx` / `Usage.tsx` / `RawJson.tsx` |
| SSE (`connectLive:1573-1590`) | `useEffect` + `EventSource`；`Last-Event-ID`；按 request.id 去重 |
| 主题 (`prefers-color-scheme` + localStorage) | `ConfigProvider theme.algorithm` + localStorage；监听 media query |
| 断点 920/620 | `Layout.Sider` 折叠为 `Drawer`；表格 `scroll={{x}}`；`Grid` |

### 7.4 主题与 CJK

```tsx
import { ConfigProvider, theme } from 'antd';
import zhCN from 'antd/locale/zh_CN';

<ConfigProvider
  locale={zhCN}
  theme={{
    algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm,
    token: { fontFamily: '"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",system-ui,sans-serif' },
  }}
>
  <App />
</ConfigProvider>
```

- 所有动态文本用 React children（自动转义），不要 `dangerouslySetInnerHTML`。
- Raw JSON 用 `<pre>{JSON.stringify(data, null, 2)}</pre>`。
- 时间用 `Intl.DateTimeFormat('zh-CN')` 或统一本地时区。
- 测试中文、emoji、长英文 URL 的换行/省略。

### 7.5 保留 / 删除

**保留**：
- `tools/audit/server.py`（API + SSE）
- `tools/audit/store.py`（SQLite schema + session SQL）
- `tools/audit/span_mapping.py`、`exporter.py`
- `config/observability.py`、`config/settings.py`
- `/api/sessions`、`/api/sessions/{player}/{conversation}`、`/api/requests`、`/api/requests/{id}`、`/api/events`
- 一轮一 trace 的粒度；SSE 事件语义。

**替换/删除**：
- `tools/audit/static/index.html` 的 vanilla CSS/JS 内容（由构建产物替换）。
- 旧的内联 DOM 渲染函数（迁移到 React 组件）。

**新增**：
- `tools/audit/web/**`（源码、锁文件、构建脚本）。
- 可选 `tools/audit/otlp.py`（OpenObserve/Phoenix OTLP exporter + attribute transform）。

### 7.6 可选 OpenObserve 接入

1. 启动：
   ```bash
   ZO_ROOT_USER_EMAIL=root@example.com \
   ZO_ROOT_USER_PASSWORD='...' \
   ./openobserve
   # 或 docker run -v $PWD/data:/data -p 127.0.0.1:5080:5080 \
   #   -e ZO_DATA_DIR=/data -e ZO_ROOT_USER_EMAIL=... -e ZO_ROOT_USER_PASSWORD=... \
   #   o2cr.ai/openobserve/openobserve:latest
   ```
2. 配置：`config.json` 增加 `audit.otlp`（endpoint/org/basic auth）或环境变量；在 `config/observability.py` 的 `setup_logfire` 里并列加一个 `BatchSpanProcessor(OTLPSpanExporter(...))`。
3. 属性 transform：把 `metadata.player_name` 复制到 `user.id`；`gen_ai.conversation.id` 已存在。若 OpenObserve 的 Sessions User 列只认 `user.id`/`enduser.id`，这一步是必需的。
4. 保留 SQLite 作为回退/原始归档；`/api/sessions` 保留给默认 UI 或过渡期。
5. 验证：在游戏里发 `AI 你好`，OpenObserve `AI Observability > Monitor > Sessions` 应出现该 conversation；点进 session 应看到 turn、tool calls、View Trace。

### 7.7 工作量估算

| 方案 | 估算 | 说明 |
|---|---|---|
| Ant Design 单文件 | M（3–6 天） | 组件化 + 瀑布图移植 + SSE + 主题 + 测试；不含大规模视觉打磨 |
| shadcn/ui | M/L（6–9 天） | 多 2–3 天设计/组装 |
| htmx + CSS | M（3–5 天） | 模板端点 + 片段 + CSS；交互上限低 |
| OpenObserve | S（1–2 天接入）+ 运维 | 不改前端；加 OTLP + 属性 transform + 文档 |
| Phoenix | S/M（1–2 天接入）+ 运维 | 加 `session.id` / `user.id` transform |
| Langfuse | M（3–5 天接入）+ 重运维 | 7 容器 + project/auth |
| Grafana/Tempo | M/L（4–7 天）+ 运维 | dashboard/provisioning；仍无会话视图 |
| Jaeger | S/M（1–2 天）+ 运维 | 无会话视图 |
| SigNoz/Uptrace | M/L（4–7 天）+ 重运维 | 多服务 |
| Logfire | S（0.5–1 天） | 只需 token/配置 |

---

## 8. 风险与坑

| 风险 | 影响 | 缓解 |
|---|---|---|
| **PRD Out of Scope 禁止 Web 框架** | 推荐方案不能直接实施 | 先改 `prd.md:154`；改成“允许组件库/构建链，但运行时仍由 stdlib 服务静态页” |
| Node/Vite 构建链 | 新增 dev 依赖、锁文件、构建步骤 | 锁定版本；提交构建产物；运行时不需要 Node；CI 可重建 |
| Ant Design v6 churn | 升级 breaking | 锁 `antd@6.7.x`；按官方 migration 升级；不追 latest |
| bundle 体积 | 首屏慢（本地可接受） | 单文件构建；按需引入组件；必要时拆 assets |
| CJK/emoji 行高/换行 | 表格/消息错位 | 系统 CJK 字体栈；测试中文/emoji/长 URL；`word-break` |
| SSE + React StrictMode | 重复连接/重复渲染 | `useEffect` cleanup；按 `request.id` 去重；保留 `Last-Event-ID` |
| XSS | 用户内容注入 | React 默认转义；禁止 `dangerouslySetInnerHTML`；Raw 用 `<pre>` |
| 大数据量 | 列表卡顿 | Ant Design Table `virtual`；服务端分页；消息按需加载 |
| 深链/刷新状态 | 刷新丢失当前会话 | URL query/hash 保存 `view/player/conversation/request` |
| 离线资源 | CDN 不可用 | 所有资源打包/放本地 `static/`，不用 CDN |
| OpenObserve AGPL | 分发/修改义务 | 内部自托管 OK；若随产品分发，法务评估；不要改名/去品牌 |
| OpenObserve 第二服务 | 端口/登录/备份/升级 | 绑定 127.0.0.1；文档化启动；保留 SQLite 回退；定期归档 |
| OpenObserve 会话 User 列 | 玩家名不显示 | 把 `metadata.player_name` 映射到 `user.id` |
| OpenObserve 实时性 | 会话列表不是 push | 依赖其刷新/时间范围；如果要严格实时，保留现有 SSE UI |
| Phoenix ELv2 | 不能作为托管服务转售 | 自托管内部使用；读 ELv2 条款；保留 attribution |
| Phoenix SQLite 临时目录 | 重启丢数据 | 设 `PHOENIX_WORKING_DIR` 到持久目录 |
| Phoenix `session.id` | 不自动识别 `gen_ai.conversation.id` | 加 transform：复制属性 |
| Langfuse 资源 | 16 GiB/7 容器 | 不作为默认；仅在已有基础设施时使用 |
| Logfire 云 | 数据离开本机 | 默认 `send_to_logfire=never`/无 token；仅显式开启；自托管 Enterprise |
| Jaeger 无会话视图 | 不满足 R6 | 只作为 trace 深挖；不要把会话 UX 寄托在 Jaeger |
| Grafana/Tempo 无会话视图 | 同上 | 不作为默认 |
| SigNoz/Uptrace 重 | 本地游戏机负担 | 不推荐 |
| htmx 4 是 `next` | 版本风险 | 用 2.0.11 stable；4.x 等稳定 |
| 品牌/仿冒 | 误以为官方产品 | 保留“MCBE Agent Audit”自有品牌；外部产品保留其品牌/attribution |

---

## 9. 外部参考（含版本/日期）

### 成熟产品
- Grafana：<https://github.com/grafana/grafana>（AGPL-3.0；v13.3.2，2026-11-24）
- Tempo：<https://github.com/grafana/tempo>（AGPL-3.0；v3.1.1，2026-10-21）；本地部署：<https://grafana.com/docs/tempo/latest/set-up-for-tracing/setup-tempo/deploy/locally/>
- Jaeger：<https://github.com/jaegertracing/jaeger>（Apache-2.0；v2.23.0，2026-11-05）；存储：<https://www.jaegertracing.io/docs/2.23/storage/>；Badger：<https://www.jaegertracing.io/docs/2.23/storage/badger/>；UI 嵌入：<https://www.jaegertracing.io/docs/2.23/deployment/frontend-ui/>；会话 issue：<https://github.com/jaegertracing/jaeger/issues/8541>；未合并 PR：<https://github.com/jaegertracing/jaeger-ui/pull/4836>
- SigNoz：<https://github.com/SigNoz/signoz>（MIT core + ee；v0.153.0，2026-12-02）；Docker：<https://signoz.io/docs/install/docker/>；AI：<https://signoz.io/docs/ai-observability/>
- Uptrace：<https://github.com/uptrace/uptrace>（AGPL-3.0；v2.2.0-rc.1，2026-12-02）；自托管：<https://uptrace.dev/get/hosted>
- Langfuse：<https://github.com/langfuse/langfuse>（MIT core + ee；v4.94.0，2026-12-04）；Sessions：<https://langfuse.com/docs/observability/features/sessions>；OTLP：<https://langfuse.com/integrations/native/opentelemetry>；Docker Compose：<https://langfuse.com/self-hosting/deployment/docker-compose>
- Phoenix：<https://github.com/Arize-ai/phoenix>（ELv2；v22.1.0，2026-11-26）；Sessions：<https://arize.com/docs/phoenix/tracing/llm-traces/sessions>；自托管配置：<https://arize.com/docs/phoenix/self-hosting/configuration>；License：<https://arize.com/docs/phoenix/self-hosting/license>
- OpenObserve：<https://github.com/openobserve/openobserve>（AGPL-3.0；v1.2.0，2026-11-24）；LLM Sessions：<https://openobserve.ai/docs/integration/ai/llm-monitoring/>；OTLP：<https://openobserve.ai/docs/reference/api/ingestion/traces/otlp/>；架构：<https://openobserve.ai/docs/architecture/>；Getting Started：<https://openobserve.ai/docs/getting-started/>；主题：<https://openobserve.ai/docs/user-guide/account-administration/management/general-settings/>
- Logfire：<https://github.com/pydantic/logfire>（SDK MIT；v6.1.0，2026-11-30）；Agents view：<https://pydantic.dev/docs/logfire/observe/agents/>；Live：<https://pydantic.dev/docs/logfire/observe/live/>；自托管：<https://pydantic.dev/docs/logfire/deploy/self-hosted-deployment/overview/>
- OTel Collector：<https://github.com/open-telemetry/opentelemetry-collector>（Apache-2.0；v0.166.0，2026-11-23）
- otel-desktop-viewer：<https://github.com/CtrlSpice/otel-desktop-viewer>（Apache-2.0；v0.9.1，2026-12-04）

### 前端框架/组件
- Ant Design：<https://github.com/ant-design/ant-design>（MIT；6.7.2，2026-11-23）；i18n：<https://ant.design/docs/react/i18n>；主题：<https://ant.design/docs/react/customize-theme>；Table virtual：<https://ant.design/components/table>；Vite：<https://ant.design/docs/react/use-with-vite>
- Arco Design：<https://github.com/arco-design/arco-design>（MIT；2.66.19，2026-11-26）
- Element Plus：<https://github.com/element-plus/element-plus>（MIT；2.14.9，2026-11-27）
- shadcn/ui：<https://github.com/shadcn-ui/ui>（MIT；CLI 4.24.1，2026-12-04）；TanStack Table：<https://github.com/TanStack/table>（MIT；9.3.1）；TanStack Virtual：<https://github.com/TanStack/virtual>（MIT；3.14.32）
- SvelteKit：<https://github.com/sveltejs/kit>（MIT；3.5.0，2026-12-04）；shadcn-svelte：<https://github.com/huntabyte/shadcn-svelte>（MIT；1.8.2，2026-11-25）
- AG Grid：<https://github.com/ag-grid/ag-grid>（MIT community + commercial；36.3.0，2026-11-04）
- DataTables：<https://github.com/DataTables/DataTablesSrc>（MIT；datatables.net 3.1.6）
- htmx：<https://github.com/bigskysoftware/htmx>（0BSD；2.0.11 stable / 4.0.2 `next`，2026-11-18）；SSE：<https://htmx.org/extensions/sse/>
- Streamlit：<https://github.com/streamlit/streamlit>（Apache-2.0；1.68.0，2026-12-01）
- Gradio：<https://github.com/gradio-app/gradio>（Apache-2.0；6.33.0，2026-12-01）
- Perfetto：<https://github.com/google/perfetto>（Apache-2.0；v59.1，2026-10-27）；嵌入：<https://perfetto.dev/docs/visualization/embedding-the-ui>
- vite-plugin-singlefile：<https://www.npmjs.com/package/vite-plugin-singlefile>（MIT；2.3.4）

### 仓库内相关文档
- `.trellis/tasks/12-05-chat-trigger-session-ux/prd.md` — R6（102-111）、Out of Scope（154）
- `.trellis/tasks/12-05-chat-trigger-session-ux/design.md` — 第 6 节（289-333）
- `docs/audit-platform.md` — 当前审计平台说明（数据模型、API、前端）
- `.trellis/spec/backend/logging-and-observability.md` — 日志/可观测性约定
- `.trellis/spec/backend/configuration-and-secrets.md` — 配置/密钥约定
- `.trellis/spec/backend/runtime-architecture.md` — Gateway/Agent 分层
- `.trellis/spec/guides/cross-layer-thinking-guide.md` — 跨层改动检查

---

## 10. Caveats / Not Found

- **没有找到维护良好、可直接复用的“React/Vue trace waterfall”组件**；Jaeger UI 不是 npm 可复用包。现有 `index.html:1293-1369` 的实现可直接移植，风险最低。
- **OpenObserve 的 dark mode/live 更新细节未在文档中完全明确**：管理设置提供 light/dark 主题颜色；trace sessions 的实时更新未查到 SSE push 文档，可能依赖查询/刷新。若“实时”是硬需求，保留现有 SSE UI 或做 spike。
- **Phoenix 的暗色/窄屏/中文 UI 未在自托管文档中明确**；内容 CJK 可显示，但 UI 英文，需实测。
- **SigNoz AI Observability 的社区版/企业版功能边界未完全确认**；官方说 self-hosted 可用，但自定义 collector 需要 processors。若考虑 SigNoz，先做 feature parity spike。
- **Logfire 自托管是 Enterprise**；官方明确没有 cloud→self-hosted 数据迁移。若用户没有 token/不接受云，不能作为默认。
- **Jaeger 会话视图 PR `#4836` 已 closed 且未 merged**（2026-12-02）；不要假设 v2.23 有 `/conversation/:id`。
- **htmx 4 仍是 npm `next`**（官方主站/文档仍以 2.0.11 为主）；生产默认用 2.0.11。
- **DataTables 主仓库是 `DataTablesSrc`**，`DataTables/DataTables` 是 legacy repo；不要看错。
- **版本/star 会变**：以上为 2026-12-05/06 的快照；实现前重新核对 release notes 和 license。
