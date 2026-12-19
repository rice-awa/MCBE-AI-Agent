# 独立复审：脚本可靠性补验

2026-12-18，分支 `fix/script-reliability-followup`。**原候选有缺陷，修复后 R1–R6 离线通过；未实机验证，不作发布验收。**

核对了 `git log`、`git diff dev..fix/script-reliability-followup` 与 [PRD](prd.md)、[设计](design.md)、[实施计划](implement.md)。`cf6c96b` 到 `dev@7965c7e` 为任务文档；原实现 `58feaa1`、验收记录 `7f919a2`。以下行号为复审修复 `e9fa06c`，Addon 路径相对 `scripts/bridge/capabilities/eval/`。

## 复现与修复

以下五个问题均先观察到反例失败，再修改生产代码并复跑。

| 等级 | 问题与失败证据 | 处理与验证 |
| --- | --- | --- |
| P1 · R1 | `deployments.ts:417` 首次异步导入早于候选登记。扣住模块加载，等重复停用成功再放行，发布和显式启用均返回成功。 | `withAdmission` 在加载前复用 `workspaceDeployments.ts:52` 的 pending 集合，锁内复核后才进入 runner。两条 `while the engine module loads` 均返回 REQUEST_CLOSED，未执行入口、v1 disabled、零定时器。已进入时仍报告可能副作用。 |
| P1 · R3 | `dynamic_code.py:806` 原来在公共查询返回后才记录世界。请求从 B 发出，桥返回前绑定 A，列表出现 A 的私有错误。 | 两列表共用 `_read_list`，在首个桥请求前记录范围，补查前及返回前复核。`rebound` 对两工具验证保留公开状态且无私有正文和执行 ID。 |
| P1 · R4 | `script_feedback.py:128` Python 将 true 等同于整数 1。只把失败实例行版本改成布尔值，直接 resume 仍产生一次模型调用和私聊。 | `Publication.matches` 复用安全整数校验。`boolean_version` 不投递；真实抛错及超时样本的三种行序仍各投递一次。 |
| P1 · R5 | `dynamic_code.py:385` 核验 B 时收到 C 的独立序号，首次快照确认 B 后提前退出，并按实例屏蔽 C。原来仅一查。 | `successor` 由已确认的 B 继续一次定向尾查，确认 C 后其账本只含 C 的 seq=2、次数 5。按信号去重，不用过早快照永久否定后续序号。 |
| P1 · R5 | `dynamic_code.py:270` 断线取消后桥仍返回旧回包，同连接标识重新绑定同世界时，旧任务在检查身份前就写入并唤醒一次。 | `late` 模拟桥吞掉取消；两次查询均在处理结果前核实任务身份。无唤醒、不替换原记录、无残留任务和缓冲。 |

## 测试与职责

- **R1** 原测试的 Promise 屏障确实包住真实 runner，受控时钟检查旧循环；另有删除重建、并发胜出、回滚和旧监听清理对照。未新增锁、计数表或存储格式。候选按取消回调身份移除，不清同名后继。
- **R2** `application.py:906` 在 finally 同步归还未消费项，消费仍由模型响应确认。原取消测试走真实队列和 request_stop，但未绑定主动诊断支持；本次接入支持并在轮次中发通知，断言只有开启时产生延后标记，停止后无诊断。响应前后、切会话、断线重绑均通过；没有手动 release。
- **R3** `agent_core.py:108` 同时负责新写与旧记录回读，复用纯数据公开字段投影，不反向导入 Gateway。两工具分别测撤权及同对话换世界，检查实际 FunctionModel 输入、JSONL、旧 turn 不改写、调用配对和计数。压缩断言检查的是进入 `_maybe_compact_history` 的消息，并非本例强制触发摘要模型；压缩回归另跑。已写入自由文本的复述不在结构化投影范围。
- **R4** Host 消费 [Addon 样本](../../../../../tests/fixtures/restore-failures.json)，定向证据、实例、执行、版本、阶段和停止状态共同判定；失败不算活实例。原 Host 的 disabled/deleted 同为移除标记，不能独立证明生产端删除行为；本次 Addon 真正执行删除、停用和随后同名发布，旧查询均无失败证明。两端是固定样本联测，不是客户端联机测试。
- **R5** 复用 Publication.buffer/accept、ScriptRegistry 和原任务槽位；查询最多首查加一次尾查。相同序号只更新较大次数，通知不能认证实例。不同实例的唤醒计数不等于模型调用次数；另由 burst 私聊与同原请求额度测试核验。没有新增诊断队列、轮询、分片或广播路径。
- **R6** `progress/guard.py:44` 是唯一状态映射，先判断 unknown、partial 和成功，再看动态工具的顶层回执。直接脚本与工作区走同一 FakeBridge 并重新绑定持久进度；另五个工具是共享映射单测，不是五次端到端桥调用。命令、文件及旧 unknown 不变。

## 第 5 节复跑

使用现有离线依赖，Python 3.12、mcbe-ws-sdk 0.4.4、pydantic-ai 2.77.0、harness 0.77.0；PATH 选用 Node 26.12.1、pnpm 9.15.9。未请求真实模型。

| 检查 | 结果 |
| --- | --- |
| Addon 指定三文件 | 92 passed |
| Host 指定八文件 | 330 passed，28 warnings，166.91 秒 |
| 按实施计划设置 OTEL 和 Logfire 的 Host 全量，仅一次 | 999 passed，31 warnings，248.44 秒，退出码 0 |
| Addon 全量、pnpm build | 22 文件 298 passed；protocol:check、TypeScript、bundle 通过 |
| git diff --check、暂存区及相对 dev 检查 | 通过 |

警告包括异步子进程析构时 Event loop is closed，另有 pytest-asyncio 默认循环作用域弃用提示。未修改 SDK 或测试环境配置来屏蔽警告。

## 证据边界与待决项

- [原记录](evidence.md) 的数量属于旧候选。原始修复前的红测是历史记录，不能从实现与测试合在一笔的提交推断执行先后。本次独立复现的是上表五个问题。三个任务文档的离线勾选按修复后结果保留，实机项仍未勾选，task.json 不改为完成。
- **需明确的边界**：若只有旧实例终态、没有可靠恢复证据也没有独立新信号，当前按终态处理，不主动轮询。若希望跨这种空窗继续保留发布归属，需要先定义 Addon 的“恢复中”证据和保留期限，不能把任意 stopped 当作故障。
- **发布前未核销**：本次本地 Addon 源码依赖为 SDK v0.4.1，protocol:check 只证明源码可用。旧候选另有 v0.4.4 记录，不能外推到本次修复。发布前需用匹配版本复验，并在获授权的 MCBE 1.26.30 独立世界做双玩家停用重进、离线重载、重连恢复和私聊可见性验证。SDK 交付调用不等于玩家实际看见。

## 2026-12-19 合入后补验

合并提交 `9c99680` 的 [CI Build](https://github.com/rice-awa/MCBE-AI-Agent/actions/runs/50492299715) 检出 SDK v0.4.4，Addon 298 项通过，构建成功；[SDK Wheel Contract](https://github.com/rice-awa/MCBE-AI-Agent/actions/runs/50492299800) 使用同版 wheel 跑完 Host，1007 项通过。上节的 SDK 同版复验已完成。独立的 [CI Python](https://github.com/rice-awa/MCBE-AI-Agent/actions/runs/50492299760) 在 Ruff 阶段停止，8 项中 5 项在合入前已存在。

### R5 交错回归

普通补查先取得 A 的 stopped 快照，B 的核验尚在等待时返回，原实现会淘汰发布，导致 B 的合法故障无人接收。新增 `test_ordinary_reconcile_overlaps_instance_check`：初测 5 失败、3 通过。修复后单、双信号分别覆盖两种返回顺序、真实终态和断线重绑，8 项均通过；旧终态携带的旧错误也不再触发额外唤醒。最终相关测试 18 项通过，CI 同范围 Ruff 通过。此次本地全量 `pytest -q --tb=short` 已出现失败，提交时尚未结束，不能沿用上一提交的全量结果。未实机验证。
