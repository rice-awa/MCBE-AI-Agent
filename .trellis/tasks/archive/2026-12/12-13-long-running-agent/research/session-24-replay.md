# 第 24 号会话：脱敏回放对比

回放代码是 [`tests/test_long_run_replay.py`](../../../../tests/test_long_run_replay.py)：
`test_reconnect_after_court` 按「回执丢失 / 回执成功」参数化（`lost=True/False`），
`test_execution_evidence` 覆盖执行成功、业务失败、部分生效、结果未知四类回执。

原会话数字来自 [PRD](../prd.md) 的记录，不是本次离线实测；回放数字来自
`pytest --durations` 与一次性检查插件（在 `/tmp` 中挂到 pytest 上统计请求数、工具调用数、
事件和 SQLite 行，不修改仓库文件）。两者分开标注。

## 结论

原会话在 180.008 秒撞上整轮时限，模型仍在纠错就被截断，场地回执与游戏循环状态都没能留到
下一轮。回放跑通了同一场景的后半段：中断轮不写入成功历史，场地与循环各只下发一次，重连后
从检查点恢复目标，并在核对 `last_success_tick` 后拒绝旧计划的重注册。

回放**不测时长**，也不证明「超过 180 秒的轮次一定会完成」——它用 `cancel_connection` 代替
超时，验证的是中断之后的宿主与续做路径。

## 原会话的事实（PRD 记录，非本次实测）

| 项目 | 值 |
|---|---|
| 整轮耗时 | 180.008 秒（触发整轮时限） |
| 工具调用 | 19 次 |
| 模型请求 | 未记录 |
| 脚本回执 | 00:20:33、00:21:21 两次等待回执超时；00:21:06 场地脚本返回成功 |
| 环境问题 | 首次写入缺 `src` 失败；重试写出 356 行 TS 后才发现 `ESBUILD_MISSING` |
| 成功历史 | 该轮超时，没有写入任何 `turn` 行，目标与进度只存在于会话记录里 |
| 检查点 | 无（功能当时不存在） |

## 回放编排了什么

模型由 `FunctionModel` 驱动，调用序列是脚本化的；回放验证宿主在给定序列下的行为，不验证
模型自己会怎么规划。

轮 1（连接 A，输入「搭乒乓球场并启动游戏」）：

1. `execute_js("return 'court'")` → 桥返回成功；
2. `execute_js(deployment_id="ball", …)` → 成功（`lost=False`）或抛 `TimeoutError`
   （`lost=True`，网关映射为 `status=unknown`、`reason=TIMEOUT`、`side_effects=possible`）；
3. 第 3 个模型请求挂起，测试调用 `cancel_connection` 模拟断线。

原会话的两次回执超时在回放里折算成一次（只让循环那一次丢回执），场地那一次固定返回成功，
对齐 PRD 记录的 00:21:06 事实。

轮 2（重建 `AgentApplication`、新连接 B、`resume` 原对话、输入「继续刚才的游戏」）：

4. `todo(read)`；
5. `list_js_subscriptions` → `eval_registry` 返回同 `turn_id`、`last_success_tick=25`；
6. 旧计划重放同一个 `execute_js` → `ProgressGuard` 在**下发前**拒绝，桥零请求；
7. 最终回答。

## 对比表

| 指标 | 原会话 | 回放 | 回放证据 |
|---|---|---|---|
| 整轮耗时 | 180.008 秒，被时限截断 | 测试墙钟 0.31 秒（`lost=True`）/ 0.16 秒（`lost=False`）；**模拟的整轮时长未测** | 实测：`pytest --durations=10` |
| 模型请求 | 未记录 | 7 次（3 + 4） | 实测：包装 `FunctionModel.stream_function` 计数，两种参数各 7 次 |
| 工具调用 | 19 次 | 5 次（`execute_js`×3、`todo`×1、`list_js_subscriptions`×1） | 实测：包装 `ProgressGuard.call_tool` 计数 |
| 实际下发的世界写 | 不可考（含 2 次超时） | 2 次（场地 + 循环各一次） | 实测断言 `len(calls) == 2`；`calls` 只记 `eval_execute` |
| 重复写入 / 重复注册 | 不可考 | 0 次；第 3 次 `execute_js` 被拦在下发前 | 实测断言 `len(calls) == 2` + `"blocked" in messages_seen[6]` |
| 玩家可见消息 | 时限后的截断回答 | 中断轮 2 条 Notice（`lost=True`）/ 1 条（`lost=False`），续做轮 1 条 `RunCompleted` | 实测：包装 `Collector.__call__`，`Notice` 2:1、`RunCompleted` 各 1、无 `RunFailed` |
| 中断轮写入历史 | 0 条 `turn` | 0 条 `turn` | 实测断言 `not app._store.load("Admin", conversation)`；插件确认 JSONL 只有 `meta` + 1 条续做轮 `turn` |
| 检查点 | 无此机制 | 1 行、2 条操作 | 实测：`progress.sqlite3` 中 `(world, player, conversation)` 唯一行，`operations` 长度 2 |
| 检查点状态 | — | `lost=True`：`acknowledged` + `observed_running`；`lost=False`：`acknowledged` + `acknowledged` | 实测：插件直接读表；`observed_running` 来自第 5 步的 `last_success_tick` |
| 目标传递 | 丢失 | 续做轮首个请求已含「搭乒乓球场」 | 实测断言 `"搭乒乓球场" in messages_seen[3]` |
| 运行证据 | 无 | `last_success_tick` 进入模型上下文 | 实测断言 `"last_success_tick" in messages_seen[5]` |
| 终态 | 超时，无历史 | 续做轮 `RunCompleted` | 实测断言 `isinstance(sink.terminals()[0], RunCompleted)` |

几处需要按机制解释的数字：

- **中断轮没有 `RunFailed`**：`cancel_connection` 先递增 generation 再取消任务，收尾路径判定
  为 stale，不再向旧 sink 发终态。这是断线语义，不是 bug；`#stop` 才保留终态发送。
- **两次 Notice 的来源**：第 2 步 `lost=True` 时网关返回「结果未知」，`ProgressGuard` 先发
  「准备修改当前世界」，再发「尚未收到确切结果」；`lost=False` 只有第一条。
- **续做轮不关闭检查点**：该轮只读不写，`ProgressStore.finish` 在 `touched=False` 时直接返回。
  所以测试结束时仍保留 1 行、0 条未决。任务当时确实未完成（球拍输入未验证），保留符合预期。
- **第 6 步为何被拦**：`_restriction` 命中「已有相同操作的意图或回执」签名规则。回放没有让
  模型尝试重搭场地（脚本里没有第二次 `court`），所以「不重复施工」在回放中只由这一条同签名
  重放证明；改成不同代码的第二次施工会按新写入处理（需先做世界只读核实）。

## 覆盖到的中断形态

| 形态 | 回放覆盖 | 说明 |
|---|---|---|
| 发送后无回执（超时） | 有 | `lost=True`；网关判 `unknown`，检查点记为未决 |
| 收到回执但 todo 未更新 | 有 | `lost=False`；操作已 `acknowledged`，计划仍是旧版本 |
| 断线 | 有（Host 层） | `cancel_connection`：取消任务、清运行时、递增 generation；不是真实 WebSocket |
| 宿主重启 | 有（同进程重建） | 新建 `AgentApplication` 复用同一 `tmp_path`；状态全在 SQLite + JSONL，进程边界不额外测 |
| 执行成功 / 业务失败 / 部分生效 / 结果未知 | 有（另一用例） | `test_execution_evidence`：工具结果与审计 `ok`/`status` 一致，`unknown` 带 `side_effects=possible` 且无 `execution_ms` |
| `#stop` | 无 | 与断线走不同恢复路径（保留运行时与提醒），回放未覆盖 |
| 权限撤销 | 不在回放 | `tests/test_progress_history.py::test_unauthorized_bind_does_not_take_ownership` |
| 两玩家 / 跨世界 / 跨对话 | 不在回放 | `tests/test_progress.py::test_revision_conflict_isolation_and_late_result` |
| 检查点写入失败 | 不在回放 | `tests/test_progress.py::test_received_without_todo_and_checkpoint_failure`（`/invalid` 路径 → `blocked`，写操作不下发） |
| 并发修订 / 迟到回执 | 不在回放 | 同上的 `gather` 双更新与 `record` 迟到断言 |
| 审计关闭 | 隐含覆盖 | 回放用默认配置（未开本地审计）；`ProgressStore` 不依赖审计开关 |

## 审查修复后的补充验证

- 默认预算离线长时运行：`MCBE_LONG_REPLAY=1 .venv/bin/python -m pytest -q tests/test_agent_budget.py::test_continuous_progress_survives_idle_timeout --durations=1`，10 次模型增量、用时 181.37 秒，终态为 `RunCompleted`。这是单独的时长实验，不计入上表的断线回放。
- `tests/test_long_run_acceptance.py`：中途将 11 分改为 5 分，下一次压缩后仍按 5 分验证；后台保存失败不下发世界写入。四类执行结果分别核对工具、审计和面向玩家的 Notice。
- `tests/test_progress.py` 和 `tests/test_workspace_execution.py`：续做时只接受对应 execution_id 的运行中周期任务成功 tick；无效回执不可重放，明确未发送可修正，变更后的产物允许按原部署 ID 更新。未知或部分生效且无法核实的写入保持阻塞。

## 尚无证据

以下一律标记为**未验证**，不能从离线回放推出：

- **时长维度**：未实跑至 3600 秒整轮上限，超时归因使用短时限验证。
- **请求 / 工具上限耗尽**：已有行为测试（`tests/test_agent_budget.py`，上限 1～2 次），
  归因、玩家文案、审计 `limit` 与不写历史都被断言；真实 300 / 1000 次上限与真实 provider
  下的表现仍未验证。
- **轮内压缩**：已有行为测试（超阈值压缩、未超阈值原样、`enabled=false` 不压）；真实长轮
  中由真实 provider 的上下文规模触发的压缩未验证。
- **写锁租约自动续期**：已有行为测试（0.12 秒租约下后台续期、退出后无残留 task、旧 token
  不能续租新租约）。
- **真实世界效果**：球场是否成型、游戏循环是否真的在跑、球拍输入与计分，全部未实机验证。
- **64 KiB**：仍保留 16 KiB（`agent.dynamic_js.max_code_bytes` 与 Addon `MAX_CODE_BYTES`），
  没有双端传输、分片与实机证据。
- **真实 esbuild 安装路径**：`NEXT.md` 记录过一次真实编译器 0.27.7 的离线通过，本次回放未涉及；
  断网 + 无缓存的降级路径只按代码阅读描述，未实跑。
- **实机乒乓球整局**：PRD 末项验收，未执行。

## 复现

```bash
.venv/bin/python -m pytest tests/test_long_run_replay.py -q -rA --durations=10
```

这是离线控制流回放，不访问真实模型、世界或外网。
