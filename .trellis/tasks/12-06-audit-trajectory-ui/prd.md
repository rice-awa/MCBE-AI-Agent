# 审计前端流式轨迹界面重做

## Goal

把审计前端从「请求列表 + 五个详情 tab」改成以**会话 → 轮次 → 轨迹**为唯一主轴的
轨迹界面：一眼看到每个对话、每个请求的完整步骤链，运行时实时生长，简洁、易用、美观。

参考实现：deepseek-harness 的 `packages/client/ui-trajectory`（紧凑账本 + 时间概览条 +
右侧 inspector + 跟随尾部）。已批准的交互原型见 `prototype/trajectory.html`（纯假数据，
仅用于确认信息架构与视觉方向，**不是**实现依据，也不进产品）。

## Requirements

### R1 单一主轴
- 左侧会话列表（玩家 / 会话 ID / 标题 / 轮次数 / 成功失败 / token / 最后活动）。
- 中间是所选会话的完整轨迹：轮次分隔 + 账本行。
- 「全部请求」降为次级视图保留（`player` 为空的请求不进会话聚合，实测库里就有 1 条）。

### R2 账本行
- 行高 36–40px；列为 序号 · kind 标签 · 单行截断内容 · 尾部指标。
- kind：`USER` / `MODEL` / `THINK` / `TOOL` / `SUB`（子调用）/ `ANSWER` / `ERROR`。
- 工具调用与结果**合并成一行**：`tool {args} → result 预览`。
- 轮次 / 调用 / 子调用三级独立折叠；搜索穿透已折叠内容。
- 思考行可展开正文；没有 block 级时钟，**不显示耗时，也不画 `—`**。

### R3 时间概览条
- 固定在账本上方，三条泳道（user / model / tool），失败用独立错误色。
- 投影：等宽（默认）/ 按耗时 / 实际时间。
- 轮内超过 1s 的空闲等待压成固定宽度并用斜纹标出（否则 120s 超时轮会把轮内 1.7s 的
  真实活动压成几个像素）。
- hover 出精确起止 / 耗时 / TTFT / token；**拖选区间过滤账本**，右键清除。
- model 条区分 TTFT 段（浅）与解码段（深）——只在后端暴露 `time_to_first_chunk` 时画。

### R4 Inspector
- 点一行 → 右侧面板，tab 随选中实体类型切换（概览 / 参数 / 结果 / 请求 / 响应 / 正文 /
  堆栈 / Raw JSON）。
- 窄屏覆盖账本，Esc 或点遮罩关闭。
- 不复用全局详情列；切换行不重置同类型的 tab。

### R5 实时
- 步骤级实时：工具 started / completed、思考与正文增量在运行期间可见（当前审计侧零写入）。
- 跟随尾部；向上滚动即暂停，出现「跟随尾部」按钮；滚到底自动恢复。
- 进行中的行只画脉动起点标记，**绝不伪造递增耗时**。
- 每帧最多合并一次渲染。

### R6 易用性
- URL 深链：刷新不丢视图 / 会话 / 轮次 / 选中行 / 筛选。
- 会话搜索走后端（当前只搜已加载的 50 条）。
- 键盘：↑ ↓ 选行、Enter 展开、Esc 关闭 inspector、`/` 聚焦搜索。
- 深色 / 浅色主题，中文 locale。

### R7 动效
- 高频数据工具：hover / 选行 / 键盘操作不做动画（瞬时状态切换）。
- 只给「新行进入」「运行中状态」「inspector 与 drawer 开合」「概览条 hover/拖选」做动效，
  全部 `transform` / `opacity`，统一 `--ease-out`，UI 时长 < 300ms，`prefers-reduced-motion`
  下保留透明度、去掉位移。具体规范见 `design.md` §7。

### R8 工程
- 前端进 CI：`pnpm typecheck` + `pnpm build` + 产物一致性校验。
- 组件复用：抽出 `KindTag` / `JsonBlock` / `StatusDot` / `Duration` / `CopyButton` 等，
  不为同一职责写第二份实现。

## Constraints

- 产物必须是**单个** `tools/audit/static/index.html`，无外链（`tools/audit/server.py:205-207`
  只有 `/` 与 `/index.html`，没有静态资源路由）。
- 不用 CDN；运行时**不新增 Node 服务**，不改 `--audit` / `--audit-port` / `tools/audit_viewer.py`
  的启动语义，API 只监听 `127.0.0.1`。
- 不新增表、不新增 migration 机制（当前 schema 是 `CREATE TABLE IF NOT EXISTS`）；
  步骤级事件写进既有 `events` 表（`record_event` 已是通用 `type + payload`）。
- 审计关闭（`audit_db: null`）时一切 no-op，不影响产品路径。
- 现有 Python 测试契约不能破：`tests/test_audit_store.py`、`test_audit_exporter.py`、
  `test_audit_api.py`、`test_audit_integration.py`、`test_observability.py`。
- `tests/test_audit_api.py:175-187` 断言静态页含 `"MCBE Agent Audit"` 与 `"EventSource"`；
  这两个字符串必须保留（或同步改测试为结构性断言）。
- 仓库约定：分支 `feature/audit-trajectory-ui`，提交信息 Conventional Commits，
  PR 目标 `dev`。本仓库不自动 push / tag / 开 PR。

## Acceptance Criteria

- [ ] AC1 后端 `/api/requests/{id}/trajectory` 返回有序步骤数组，message part ↔
      `execute_tool` span ↔ `chat` span 按 `tool_call.id` 关联正确；历史消息与本轮消息
      用 `pydantic_ai.new_message_index` 区分，缺失时回落到「全部视为本轮」。
- [ ] AC2 `/api/events` 的 `request.updated` 帧带 span 增量且**不带整行 request**；
      `Last-Event-ID` 续传语义不变（`tests/test_audit_api.py` 现有断言通过）。
- [ ] AC3 `input_messages_json` / `started_at` 只由根 span 或 Host 写入，子 span 不再覆盖。
- [ ] AC4 Agent 运行期间审计库能看到工具 started / completed 与思考 / 正文增量事件；
      审计关闭时无副作用。
- [ ] AC5 前端轨迹界面满足 R1–R6；`pnpm typecheck` 与 `pnpm build` 通过，
      `tools/audit/static/index.html` 与源码构建结果一致。
- [ ] AC6 动效符合 `design.md` §7；`prefers-reduced-motion` 下无位移动画。
- [ ] AC7 前端 CI job 能发现「产物与源码不同步」。
- [ ] AC8 用库里最大的一轮（46 spans / 31 次工具 / 72k 字符 `input_messages_json`）
      验证界面可用且不明显卡顿。
- [ ] AC9 `docs/audit-platform.md` 更新为新的信息架构、API 与数据模型。
- [ ] AC10 真实 MCBE 客户端流量未实机验证的部分如实标注「未实机验证」。

## Notes

- 关联但**独立**的交付物：游戏内 `stop` 命令（终止 Agent 运行 → 审计里 `error_code=CANCELLED`）。
  它由另一个任务实现，见 `design.md` §9 的接口预留；本任务只在轨迹界面正确呈现
  `CANCELLED`（与 `TIMEOUT` / `LLM_ERROR` / `USAGE_LIMIT` 一样作为 ERROR 行）。
