# 执行计划：审计前端流式轨迹界面

顺序与依赖见 §2。并行批次见 §3。所有子代理的共同约束见 §1。

## 1. 子代理共同约束

- **Active task**：`.trellis/tasks/12-06-audit-trajectory-ui`。开工前按顺序读：
  `prd.md` → `design.md` → 本文件 → `implement.jsonl` 列出的规格。
- **分支**：`feature/audit-trajectory-ui`（已创建，**不要**切分支、**不要**提交）。
  子代理不执行 `git commit` / `git push` / `git switch`。
- **只改自己负责的文件**（§3 的「改动文件」列）。别的文件发现问题就写进最终报告，不要顺手改。
- **契约**：`tools/audit/web/src/types.ts` 是前后端唯一数据契约。发现契约不够用时，
  在报告里写清「需要新增什么字段、为什么」，由主会话统一改，不要各自扩字段。
- **复用**：kind 标签 / 状态点 / 耗时 / JSON 块 / 复制按钮一律用
  `src/components/atoms/*`；格式化一律用 `src/format.ts`；颜色 / 间距 / 圆角 / 阴影 /
  动效曲线一律用 `src/styles/tokens.css` 的变量。**不要写裸色值，不要另起一套曲线或时长。**
- **安全**：所有动态文本走 React children，禁止 `dangerouslySetInnerHTML`，禁止把用户数据
  拼进 HTML 字符串。
- **动效**：严格按 `design.md` §7。hover / 选行 / 键盘 / 折叠 / tab 切换**不做动画**；
  只动 `transform` 与 `opacity`；只用 `--ease-out` / `--ease-in-out` / `--ease-drawer`；
  不用 `transition: all`；不用内置 `ease` / `ease-in`；不用 `scale(0)`；
  持续状态用 `@keyframes`，可能被快速重复触发的用 `transition`；
  `prefers-reduced-motion` 块随动画一起写。
- **产物纪律**：`tools/audit/static/index.html` 是**提交的单文件产物**，只有主会话能
  `pnpm build`。子代理验证自己的组件用 harness（§4），**绝不**运行 `pnpm build` /
  `pnpm dev`，也**绝不**写 `tools/audit/static/`。
- **验证**：每改完一批就跑 `cd tools/audit/web && pnpm typecheck`（必须 0 error）。
  组件必须用 harness 实际渲染并截图自查（§4），不许只靠读代码。

## 2. 顺序与依赖

```
阶段 0（主会话，已完成）
  types.ts / format.ts / styles/tokens.css / styles/atoms.css
  components/atoms/* / dev/harness.tsx / dev/fixtures.ts / vite.harness.config.ts
        │
        ├── 阶段 1A 后端（1 个代理，独占 tools/audit/*.py + services/agent/agent_core.py
        │           + config/observability.py + tests/test_audit_*.py）
        │           └─ 产出 /api/requests/{id}/trajectory、SSE span 增量、step.* 事件、
        │              覆盖保护修复、/api/sessions?q、/api/requests?conversation
        │
        └── 阶段 1B 前端组件（3 个代理并行，互不碰文件）
               ├─ ledger   ：Ledger / TurnHeader / LedgerRow / ThinkBlock
               ├─ strip    ：TimelineStrip
               └─ inspector：Inspector / InspectorTabs
                       │
                       └── 阶段 2 主会话：App.tsx + store.ts + url.ts + api.ts 接真后端、
                           删旧组件、pnpm build、更新 docs、前端 CI
```

1A 与 1B 可同时跑：1B 只依赖 `types.ts`（已完成）和 fixtures，不依赖后端。
1A 内部**必须串行**（它独占所有 Python 文件，且 `tests/` 不能并行改）。

## 3. 批次

### 1A · 后端（`general-purpose` × 1，串行）

**改动文件**：`tools/audit/trajectory.py`（新）、`tools/audit/server.py`、
`tools/audit/store.py`、`tools/audit/span_mapping.py`、`tools/audit/exporter.py`、
`services/agent/agent_core.py`、`config/observability.py`、
`tests/test_audit_trajectory.py`（新）、`tests/test_audit_api.py`、
`tests/test_audit_exporter.py`、`tests/test_audit_store.py`、
`tests/test_audit_integration.py`、`tests/test_observability.py`。

**任务**（顺序执行，每步后跑相关 pytest）：

1. `tools/audit/trajectory.py`：`build_trajectory(request, spans, messages) -> list[dict]`，
   纯函数，严格按 `design.md` §3 的拼装规则与排序。
2. `GET /api/requests/{id}/trajectory`（`server.py`），返回
   `{steps, turn_count, has_new_message_index}`；request 不存在 → 404。
3. `design.md` §4 的其余 API 加法：SSE `span` 增量 + 精简 request 行、
   `/api/requests?conversation=`、`/api/sessions?q=`、`chats[]` 补 TTFT / cost /
   reasoning / finish / response_id、`tools[]` 补 `channel`、`_SSE_POLL_SECONDS` 150。
4. `span_mapping.py`：`input_messages_json` 与 `started_at` 只允许根 span 写
   （修 last-writer-wins）。
5. 步骤级事件：`agent_core.py` 事件循环加可选同步回调 `audit`
   （`Callable[[str, Mapping[str, Any]], None]`），`observability.py` 提供
   `record_step_event`，`AgentApplication` 注入。类型见 `design.md` §5。
   **回调不得 await、不得抛异常、审计关闭时为 None**。
6. 测试：`tests/test_audit_trajectory.py` 覆盖拼装规则（tool_call ↔ span 关联、
   new_message_index 缺失回落、子调用、错误行、排序、运行中 t1 为 null）；
   扩充现有测试覆盖新 API、SSE span 帧与精简行、覆盖保护、step 事件。

**验证**：`.venv/bin/python -m pytest tests/test_audit_store.py tests/test_audit_exporter.py
tests/test_audit_api.py tests/test_audit_integration.py tests/test_observability.py
tests/test_audit_trajectory.py -q` 全绿；额外跑一次完整 `pytest -q` 确认没有回归。

**不做**：不改 schema（不加列 / 不加 migration）；不改 `cli.py` / `audit_viewer.py` 的
启动语义；不改端口与监听地址；不引入 WebSocket；不做保留策略；不改 `tests/test_audit_api.py`
里静态页两个字符串断言以外的既有断言。

### 1B · 前端组件（`general-purpose` × 3，并行）

三个代理各自只改自己的文件 + 自己的 harness 入口（`dev/<name>.tsx`），共用
`dev/harness.tsx` 与 `dev/fixtures.ts`（**只读**，不要改；fixtures 不够用时在自己的
harness 里本地补数据）。

| 代理 | 产出 | 改动文件 |
|------|------|----------|
| ledger | 账本：轮次分隔 + 行 | `src/components/ledger/Ledger.tsx`、`TurnHeader.tsx`、`LedgerRow.tsx`、`ThinkBlock.tsx`、`src/styles/ledger.css`、`dev/ledger.tsx` |
| strip | 时间概览条 | `src/components/strip/TimelineStrip.tsx`、`src/styles/strip.css`、`dev/strip.tsx` |
| inspector | 右侧面板 | `src/components/inspector/Inspector.tsx`、`InspectorTabs.tsx`、`src/styles/inspector.css`、`dev/inspector.tsx` |

各自的要求见 `design.md` §2/§6/§7 与 `prd.md` R2/R3/R4。**每个代理必须**：
- `pnpm typecheck` 0 error；
- harness 实际渲染 + 截图自查（浅色 + 深色 + 窄屏 390px），把截图路径写进报告；
- 报告里列出：做了什么、契约有没有不够用（要什么字段）、已知局限。

### 阶段 2 · 主会话集成（1B 全部完成 + 1A 的 API 就绪后）

1. `src/api.ts`：按 `types.ts` 重写客户端（trajectory、sessions?q、requests?conversation）。
2. `src/store.ts`：`useReducer` + SSE 合并（`design.md` §6「流式合并」）。
3. `src/url.ts`：深链读写。
4. `src/App.tsx`：布局 + 路由同步，< 200 行；`src/styles/app.css`。
5. 删除旧组件（`App.tsx` 之外全部 13 个 + `filters.ts` + `Waterfall.tsx`）与
   `format.ts` 里的兼容导出。
6. `pnpm typecheck` → `pnpm build` → 确认 `tools/audit/static/index.html` 无外链。
7. 前端 CI job：`.github/workflows/` 新增或扩展（typecheck + build +
   `git diff --exit-code tools/audit/static/`）。
8. `docs/audit-platform.md`：更新信息架构、API、数据模型、动效、限制。
9. 真实数据验证：用 `data/audit.sqlite3` 里最大的一轮（46 spans / 31 工具）跑一遍。

## 4. Harness 用法（子代理必读）

```bash
cd tools/audit/web
# 写好 dev/<name>.tsx 后：
HARNESS=<name> HARNESS_OUT=/tmp/audit-harness-<name> pnpm harness
python3 -m http.server 88xx --bind 127.0.0.1 --directory /tmp/audit-harness-<name> &
playwright-cli goto http://127.0.0.1:88xx/<name>.html
playwright-cli console          # 必须是 0 error
playwright-cli screenshot --filename=/tmp/<name>-light.png
```

- **端口**：ledger `8811`、strip `8812`、inspector `8813`（各用各的，别撞）。
- **产物目录与 vite 缓存**：`HARNESS_OUT` / `HARNESS_CACHE` 默认带 `<name>` 后缀，
  不要覆盖别人的。
- 深色自查：`playwright-cli --raw eval "document.documentElement.dataset.theme='dark'"`。
- 窄屏自查：`playwright-cli resize 390 844`。
- 截图必须实际用 Read 看过再下结论。

## 5. 评审门

- 1A 完成 → 主会话跑完整 `pytest -q` + 抽查 `/trajectory` 真实数据。
- 1B 每个代理完成 → 主会话看截图 + `pnpm typecheck`。
- 阶段 2 完成 → `pnpm build` + 产物 diff + 真实数据渲染 + 文档更新。
- 全部完成 → `task.py finish` 前的 spec 更新与提交由主会话做。
