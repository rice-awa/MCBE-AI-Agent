# 离线验收记录：脚本发布、恢复与故障反馈

**基线**：抓取远端后，`origin/dev` = `c4205c3a11042cadc2730f6a94d5ce83dccebd7b`；在该提交上新建 `fix/script-reliability`。可从包含本记录的 Git 修复提交复核候选；没有更改默认分支或 SDK。历史审查的版本与数据见 [research.md](research.md)，不是此次测试结果。

**证据边界**：Addon 使用测试用 Minecraft 属性、事件和时钟；Host 使用临时目录、实际工具/应用、FunctionModel、SDK 业务处理器，以及只替换网络/交付末端的 FakeBridge。没有真实模型、真实世界、玩家隐私正文或客户端回执。私聊的断言是“SDK 收到仅针对指定玩家的一次完整提交”，不是“玩家已读”。测试过程不需要第三方 MCP 或远程遥测。

## 反例与修复后的观测

| 项 | 基线反例 | 离线观测与复核点 |
| --- | --- | --- |
| W1 停用、删除、过期快照 | 测试工程被停用后仍重写已清空的顶层标记；仅查 disabled/定时器看不出。后续快照状态在第一个工程等待期间改变时仍会进入。 | `eval-workspace-deployments.test.ts`：正对照部署开始次数 1，模拟同代两次并发恢复及再次恢复后计数为 2（只新增一次），一个活动循环。停用、failed、删除、同版本重建四个快照：顶层标记无新增、监听 0、定时器 0。已进入入口时停用、删除或替换可在屏障放行前完成；换版后只有新版循环执行。不能撤销旧入口已经执行的顶层写入。 |
| W2 执行 ≠ 保存 ≠ 效果 | 临时超时文案否认世界写入；进入口后抛错被记为未发送；无任务也声称已登记。 | Addon 实际顶层属性已写、抛错/业务失败/超时均未保存，旧版循环保留；回滚成功验证原存储值，回滚读回不符标未知。Host 的 `test_guard_binding_and_wire_receipt` 从工作区 TS、进度、Binding 到 bridge 捕获同一次真实调用。工具原文、执行阶段、进度分别覆盖入口前拒绝、已进入失败、超时、已保存未激活及不完整/未知；未重发。完成无资源不声称注册，注册不冒充首拍成功。 |
| W3 原执行关联与 C1 旧入口 | 基线持久结果中缺少原 execution_id；旧合法 ID（如 `球场.v1`）被持久规则误拒。 | 进度 intent 的 execution_id、实际请求、发布账本及工作区审计按原 ID 匹配；compile_hash 等于 wire 代码摘要；无进度直接调用也能发布。持久工具为有类型单入口，未启用、预检失败或 check_only 不写世界。覆盖两种 schedule 写法、Unicode/点、128/129 边界、空白及未给 ID。 |
| F1/F2 谁来唤醒 | 基线真实业务入口在运行期发首错返回 `CAPABILITY_FAILED`，在回执前发首错则无后续私聊。 | `test_business_fault_wakes_only_publisher_after_last_request` 直接调用注册的 `host.script.runtime_error`；FunctionModel 最后的自然请求正在生成时/发布确认之前到达的同一错误重复上报：原终态一次，额外无工具模型请求一次。另测自然后续请求只注入一次（无额外请求）、不同原请求诊断中到达、冷却中玩家抢先、队列满、#stop、超时、撤权及切会话；每原请求额度独立且有界。 |
| F3 消费与通知 | 历史“delivered”不证明真实 tellraw 收到短句；流末尾可能仍留在缓冲。 | 同一测试抓真实私聊交付器的出站边界：短句“球已停”完整、一次、仅 Alex；恢复测试使用长 CJK/emoji 文本与无标点尾段。SDK 返回零、抛错、连接消失、撤权，不记通知成功，也不续调模型。不产生第二轮玩家历史；日志分 `model_consumed` 与 `notification_submitted/failed/skipped`，仅记录定位字段。 |
| F4 重连与隔离 | 切对话后的列表仍有私有错误；仅直接 resume 不触发身份恢复。 | `test_reconnect_resume_is_first_action`：没有预置世界、没有先 submit；真实 host.session.request 恢复同一存档：一次身份查询、按原执行 ID 一次定向补查、恢复实例与原版本一致、一次私聊；换世界/身份不可用均零补查零通知。两个列表只在可信原对话公开定位，其他会话仍可看原有公共状态；旧版本、已退役实例、另一个玩家均不得消费。 |
| F5 开关与预算 | 关闭主动模式，后续自然请求中没有可消费的首错。 | `test_natural_request_keeps_separate_budgets` 比较模型实际收到的文本：开/关 × 普通预算 400/2048，上一轮中断提醒、普通提醒、截短后定位均保留；只发生一次自然请求。极小 provider 窗口不发空诊断、不消费错误，记录 budget。 |

独立检出原提交并拷入新增断言作对照：W1 初次针对性运行 6 项失败、13 项通过；Host 选择的 19 项在基线全部失败，包含 3 项因旧版 confirm 接口不接受连接参数而提前退出，不能把它们当作“直接 resume 已实测有零次查询”的证据。与现行行为直接可比的基线结果包括真实回复 CAPABILITY_FAILED、待处理后没有私聊、自然请求缺少首错、两个列表的错误隔离失败、工具结果缺 execution_id。重连旧表现的独立证据另见原始审查。

## 独立代码审查后的追加对照

- 显式启用同一停用版本时，两次请求共享入口及其结果，不持有存储锁等待。相邻测试 `coalesces explicit enables without blocking` 先观察到 **3 项失败**；修正后计数均为 1。停用或删除不阻塞、候选不激活；正常完成只有一个循环。另用受控屏障截住“入口完成、尚未提交”的间隙，此时旧候选虽已离开待执行队列，同版本停用仍使它的最终激活令牌失效，不能再次写为 enabled（先红后绿）。
- 共享部署行使用 Addon 的真实公开形状（内层只有 target/instance/state 和计数）。按外层部署 ID、版本和准确的实例匹配已经核实的原会话发布账本；同名换版不能借用旧回执。未匹配的 runtime 回执记 unknown，保留旧有效实例，不重放。工具用可信宿主会话而不是模型参数；异步读取期间撤权/切会话时只留下公共字段。
- 没见过的实例不能仅凭一条故障包接管。对归属有效、签名匹配的已有持久发布做一次合并、限时、按执行 ID 的只读查询：仍为 C 则不改变记录；确为新 B 才换代和唤醒。查询超时只合并同序号，不封死新首错；满槽时按可信发布等待，不丢新信号；断线早于任务首次运行也释放槽位。退休/错版本/未授权的包不触发错误通知。旧事件的注册和处理失败代码仍公开，任意大写正文不是公共代码。
- 新增定向断言（`test_explicitly_foreign_runtime_is_not_a_registration`、`test_unseen_world_instance_requires_authoritative_confirmation`、`test_scoped_lists_keep_public_status_and_drop_foreign_faults` 等）离线新检查 19 项、实例/清理定向检查 17 项、单槽及瞬断 5 项通过（集合有交叉，不累加）；Addon 全量 22 文件 **289 项通过**，类型检查、打包及协议校验通过。

## 原归档五项校准

- [工作区持久化 B](../archive/2026-12/12-16-workspace-persistence/prd.md)：B1 对照旧 ID；B2 加顶层计数；B3 前后两次资格复核；B4 验实际副作用和回读，不沿用旧勾选作为证明。B5 原授权/预检/资源释放保留。
- [主动送达 A](../archive/2026-12/12-16-script-fault-followup/prd.md)：A1 最后一次请求、A2–A4 预算/原会话/关闭开关、A5 私聊均改为真实输入或提交边界作证。
- [父任务](../archive/2026-12/12-16-script-reliability/prd.md)：A+B 离线联测覆盖恢复后新实例沿原版本、会话、玩家私聊；不是两个子函数返回成功就算通过。
- [世界身份](../archive/2026-12/12-16-persistent-world-identity/prd.md)：本次只补重连身份解析与归属，不解释历史 UUID 变号，不归并目录；原调查和实机项保留。
- [beforeEvents](../archive/2026-12/12-16-dynamic-js-before-events/prd.md)：按原有断言重跑同步取消、玩家隔离、受限阶段解绑与重载清理，不改该能力或规则。

## 复核与尚缺证据

在同版 SDK、锁定的 Addon 依赖和已准备的 TypeScript 预检器下运行。Host 全量测试应在**没有外网路由、仅启用回环接口**的环境中运行；不需要公网文档 MCP、OTLP 导出器、模型密钥或生产配置。使用内存/临时本地审计的测试需启用本地 span 采样。可在已准备好依赖的隔离容器内运行以下命令；本次 Host 测试另外在网络命名空间启动时先断言只有回环接口、没有外网路由，并禁用非本机 HTTP、DNS 与代理。命令：

```sh
OTEL_TRACES_SAMPLER=always_on OTEL_TRACES_EXPORTER=none OTEL_METRICS_EXPORTER=none \
  OTEL_LOGS_EXPORTER=none LOGFIRE_SEND_TO_LOGFIRE=false .venv/bin/python -m pytest -q
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
git diff --check
```

历史 session-31 离线回放在采用新的默认拒绝私有读取后，需要与正式 Host 一样绑定鉴权与当前会话。补上夹具的测试连接/管理员/活动会话复核后，原有六个桥调用（包括两次定向读取）、次序和回复效果断言原样通过。

**最终候选**：独立审查提出的问题及复查均已处理。针对同一份审查通过的源码和测试，Host 全量 **961 passed，31 warnings，0 failed**；Addon 全量 **22 文件 / 289 passed，0 failed**；协议校验、TypeScript、打包与 `git diff --check` 均通过。所有 Host 网络仅回环，无真实模型推理。

**未实机验证**：本环境没有获授权且满足 MCBE 1.26.30 基线的独立存档、运行中的行为包和两名玩家。真实停用重进、离线恢复、开关/抢占与双人私聊可见性、SDK 消息是否在客户端显示，以及世界 UUID 异常根因均未核销；不归档为全项完成。
