# 回合中途消息：steering / queue 双模式

## Goal

玩家在 Agent 执行途中（工具循环、流式输出）再发一条消息时，目前只能排到下一轮，等整轮结束后
才被处理。本任务新增两种可选语义：

- **steer（默认）**：消息注入当前 run，模型在下一次 model request（通常是下一次工具调用之后）
  就能看到，可立即改变执行方向。
- **queue**：消息等当前轮完整结束后，再作为新的一轮处理（现有行为）。

主流 coding agent 已收敛出这两种模式（Codex CLI 的 steer、ACP `session/inject` 提案、
Cursor / Claude Code / Gemini CLI 的 queue），本任务按同样的语义实现，默认 steer。

## Background（已核实事实）

| 事实 | 证据 |
|------|------|
| `submit` 同步受理并创建后台 task；同一玩家第二轮会阻塞在 `async with self._lock_for(player_key)` | `services/agent/application.py:144-220`、`:258` |
| 现有背压只有 `_pending >= agent.max_pending_per_player` → `SubmitResult.busy()` | `services/agent/application.py:174-176`；`config/settings.py:334` |
| 没有消息队列对象，排队顺序由 `asyncio.Lock` 的获取顺序决定 | `services/agent/application.py:111-122`、`:1010-1015` |
| Agent 只用静态 `tools=` 构造，没有 capabilities / hooks / `Agent.iter` | `services/agent/agent_core.py:80-95` |
| 生产路径只用 `run_stream_events`，`AgentDeps` 每轮新建 | `services/agent/agent_core.py:285`；`services/agent/application.py:314-323` |
| 成功轮次把 `final.new_messages()` 写入 JSONL `turn` 行；失败/取消不写 | `services/agent/agent_core.py:461-466`；`services/agent/history.py:208-255` |
| pydantic-ai 2.77 提供 `RunContext.enqueue(content, priority='asap' \| 'when_idle')` | `.venv/.../pydantic_ai/_run_context.py:1162` |
| `before_model_request` 中 enqueue 的内容送达**正在准备的**请求；`after_model_request` 中 enqueue 会 redirect 即将结束的 run 再发一次请求 | 本仓库 venv 用 `FunctionModel` 实测（见 `design.md` §2） |
| 游戏内事件是封闭 union，`Notice` 走灰色 tellraw，不进入答案流 | `services/agent/events.py:60-67`；`services/gateway/delivery.py:223-226` |
| 网关两条入口都走 `AgentApplication.submit`，`STEERED` 保持 `accepted=True` 即可被 addon 正常回显 | `services/gateway/business.py:158-171`；`services/gateway/command_handlers.py:208-260`；`MCBE-AI-Agent-addon/scripts/ui/panels/agentConsole.ts:86-115` |

## Requirements

### R1 配置

- 新增 `agent.mid_turn`：
  ```json
  "mid_turn": { "mode": "steer", "notify_in_game": true }
  ```
- `mode` 只接受 `"steer"` / `"queue"`，默认 `"steer"`；非法值在启动时由 Pydantic 拒绝。
- `notify_in_game` 默认 `true`：steer 受理时向该玩家发一条灰色 tellraw 提示。

### R2 steer 语义

- 仅当该玩家存在**活跃 run**（已注册 steer inbox）时生效；compaction / trim 等 run 开始前的
  窗口按 queue 处理。
- 消息在**下一次 model request** 前注入，模型在工具调用之后即可看到。
- 若消息在最后一条回复流式期间到达，run 应再发起一次请求处理它，不得丢失。
- steer 不创建新 task、不改变 `response_id`、不递增 generation；本轮历史（`new_messages()`）
  包含该消息。
- 容量复用 `agent.max_pending_per_player`；超限返回 `BUSY`。
- `submit` 返回 `accepted=True, reason="STEERED"`。

### R3 queue 语义

- `mode == "queue"` 时行为与现状一致：消息作为独立的一轮排在当前轮之后，拥有独立
  `response_id` 与独立 JSONL `turn` 行。

### R4 取消与残留

- `#stop` / 断线取消时，尚未送达的 steer 消息丢弃，不自动续跑新的一轮。
- 正常完成或失败结束时，若仍有未送达消息，重新入队为下一轮（此时走普通 queue 路径）。

### R5 可观测性

- 审计新增 `step.steered`（`enqueue_id`、字符数），仅在本地审计开启时写入。
- `python cli.py info` 打印 `mid_turn` 模式。
- 系统提示词说明：执行途中出现的用户消息是对当前任务的修正/补充，应立即采用。

## Acceptance Criteria

- [ ] steer 模式下，工具执行中提交的第二条消息出现在同一 run 的下一次 model request 中。
- [ ] 最后一条回复流式期间提交的消息触发一次额外请求，内容进入 `new_messages()`。
- [ ] queue 模式下，第二条消息不进入第一轮历史，第一轮结束后作为独立轮次执行。
- [ ] 同一玩家在 steer 模式下仍保持串行；不同玩家互不影响。
- [ ] `max_pending_per_player` 满时 steer 提交返回 `BUSY`。
- [ ] `#stop` 后不因残留 steer 消息自动开启新一轮。
- [ ] 非法 `agent.mid_turn.mode` 启动失败并指出字段。
- [ ] `python cli.py info` 显示 `mid_turn` 模式。

## Out of Scope

- 消息撤回（`dequeue`）与 UI 上的"发送 / 排队"选择器。
- `priority='when_idle'`：它会把消息折进同一个 run/turn，与"整轮结束后再处理"的语义不符。
- 多客户端注入权限模型（ACP 提案中的 `session.inject` 全量语义）。
- 实机 MCBE 验证：实现完成后需单独做 smoke，未验证项如实标注。
