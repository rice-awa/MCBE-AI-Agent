# 实施与验收计划

[验收编号](prd.md#acceptance-criteria) · [技术设计](design.md) · [产品规则与示例](../../design/proposals/permissions.md)

任务已启动。从同步后的 `dev` 建 `feature/permission-presets`，带上本任务和设计文档。在隔离工作树复用主工作树依赖。各批共享同一授权契约，按顺序集成，全部执行入口接齐后再交付。勾选须附可复查结果；实机受阻时在相应条目写明原因。

## 批次一：默认预设与纯规则（A1、A3）

- [x] 用参数化用例逐格固定[四个预设](../../design/proposals/permissions.md#四个预设)及管理权例外；区分空管理员名单、真实管理员、开发模式、未认证玩家。锁定 `auth.admins` 大小写与空白规则。
- [x] 实现节点目录、动作与组合条件、单角色解析和来源解释。覆盖[优先级反例](design.md#解析与持久化)、世界替换角色、跨层删除后继承、精确与通配符、未知世界仅暂拒受影响动作。
- [x] 增加可省略的主配置字段和严格的差异文件校验。将提案 JSON 作为样例逐份解析，验证自定义继承、保留身份、未知字段和节点、错误引用、循环、重复键、归一化重名、非布尔值、无效 UUID。同步 `config.example.json`、配置表、忽略规则和启动检查。

验证记录：`test_permissions.py`、`test_permission_store.py`、`test_cli_config_validation.py`、`test_startup.py` 合计 156 项通过，覆盖前两批的规则、存储与配置。

通过条件：只依赖内存和临时目录即可证明全部解析结论；读取、初始化、启动、查询都不产生差异文件。

## 批次二：Host 装配、存储与热重载（A1–A4、A9）

- [x] 从 `cli.py` 向 Gateway、Agent 注入同一个服务。复用已有世界解析、缓存和断线清理；用延迟返回验证钩子不阻塞、旧结果不污染新连接。`info` 不启动监听，不打印授权表。
- [x] 实现首写、幂等、串行写和原子发布；外部编辑与手动重载共用校验。模拟目录尚不存在、首次创建冲突、竞争写、重命名、替换失败、写入中取消和关停。比对实际文件、内存版本与回执。
- [x] 验证坏文件启动拒绝、运行中保留上版、丢失后拒绝覆盖、合法 `{}` 清空和自动恢复。关监听后验证手动重载和游戏内修改仍可用。覆盖变更摘要与拒绝日志脱敏。

通过条件：管理员同时更新不同玩家不丢记录；检测到外部修改时不给旧写入成功回执。旧版快照仍被使用时能解释原因。

## 批次三：命令、聊天与玩家状态（A2、A3、A5、A7）

- [x] 接入[管理命令](../../design/proposals/permissions.md#管理命令)全部语法及帮助。验证离线目标、带空格名字、错误引号、非法值、缺参、多参、越权、尝试修改 `admin` 与 `mcai.permissions`。检查拒绝不会生成文件、进入模型或广播。
- [x] 让命令、简写、错误提示和帮助使用相同条件。核对 `#models`、`#use`、`#help model`、广播管理和权限查询。保留本人会话、停止、登录凭据隔离以及按存档保存的广播策略；修改命令回执走现有私聊交付。
- [x] 从聊天栏和 DDUI 分别提交，验证同连接不同玩家、同名玩家跨世界和断线重连。覆盖撤回模型权限时的新输入、排队请求、同轮补充、残留补充、模型重试，以及公开范围变更后不混入旧轮。

通过条件：核对实际 provider 调用次数、身份、交付目标和广播文件；旧非默认请求被明确拒绝，后续新问题可用默认实例。

## 批次四：模型展示和实际执行（A5–A7）

- [x] 用 `FunctionModel` 捕获有权、无权、同轮撤权与下一轮获权时的实际工具定义、Skill、历史与说明。保留按需展示、预算及只读查询；确保无权玩家看不到工作区路径或脚本指南。禁用持久化后，已开启的预检和个人调度仍可用。
- [x] 接通 `run_command` 两通道、动态 JS `grants` 和 `host.command.request`。覆盖旧授权回调、未认证身份、黑名单、复合命令与嵌套 `execute … run`；拦截时断言网关下发次数为零。
- [x] 依据规范化参数检查内联脚本、订阅、列表、同名个人调度与世界部署的新增、覆盖、停用、删除。核对 `target` 缺省和显式值、`list_js_runtime` 私有字段隔离、`workspace_status` 无查询权时不访问部署列表。
- [x] 接入 Harness 文件读写、进度预编译、实际运行、持久部署、轮末草稿发布和两种导出。分别验证 `check_only`、省略生命周期、已缓存产物、无进度、配置禁用与指南收起。已有文件版本冲突仍返回 `FILE_CHANGED`。

通过条件：除模型实际可见内容外，直接重放旧调用并核对文件变化、部署请求、最终导出目录和回执；每个组合动作至少覆盖缺一项权限的拒绝路径。

## 批次五：撤权时序、恢复与诊断（A7–A9）

- [x] 用事件屏障暂停排队、取锁、源码提交、编译、导出目录发布、脚本下发和等待回执，切换策略后继续。按[时序表](design.md#在线变更的生效边界)核对每个提交点，避免用固定睡眠猜时序。
- [x] 为进度记录引入可比较的能力集合。验证角色改名但能力不变、无关玩家改权、有效能力变化、旧数据、原会话恢复、存储失败和已发请求延迟回执。不能覆盖被隔离的旧任务。
- [x] 对同轮故障注入与后台主动诊断分别验证脚本撤权、选模撤权、原连接断开、换世界或会话，检查模型调用、消费标记、私聊和广播。核对已经登记的实例保留，后续命令请求重新鉴权。
- [x] 检查运行路径中仍读取 `is_admin`、`auth.admins`、`command_denylist` 的调用点，逐一说明用途或消除错误旁路。核对拒绝、写入失败和重载审计的身份、来源、结果与脱敏。

## 离线验证入口

2027-01-01 分组验证结果

- A1–A4 的权限规则、文件竞争、重启和恢复用例通过。`test_permission_host.py` 验证 Host 使用同一份权限服务，`test_agent_permissions.py` 验证断开后的迟到世界标识不影响新连接。
- A5–A7 的命令、DDUI、选模撤权、HTTP 重试、模型工具展示和脚本回调用例通过。`test_workspace_permissions.py` 覆盖等锁、编译、导出改名和下发后撤权。TypeScript 冷启动超时的用例已定向复测。
- A8 的进度归属、旧数据隔离、迟到回执和故障诊断用例通过。A9 的三份升级示例已用实际解析器核对选模、游戏命令与世界广播结果。审计脱敏见 `test_permission_store.py`。
- 运行路径中 `auth.admins` 仅用于权限服务和 CLI 人数摘要。`run_command` 与 `ctx.cmd` 在授权后仍检查 `command_denylist`。


使用主工作树虚拟环境的 Python，在目标工作树根目录运行。按批次运行相关组即可，变更覆盖到的相邻测试一并更新。保留旧用例的业务意图：需要授权的成功路径显式给角色，另测普通玩家默认拒绝，不用全局 `dev_mode` 掩盖失败。

```bash
python -m pytest -q tests/test_permissions.py tests/test_permission_store.py tests/test_permission_host.py tests/test_cli_config_validation.py tests/test_startup.py
python -m pytest -q tests/test_gateway_commands.py tests/test_gateway_v2.py tests/test_broadcast.py tests/test_jwt_handler.py tests/test_stop_command.py
python -m pytest -q tests/test_agent_minimal.py tests/test_agent_permissions.py tests/test_gateway_retry.py tests/test_steering.py tests/test_skills.py tests/test_tool_manager.py tests/test_mcp_wiring.py
python -m pytest -q tests/test_tool_run_command.py tests/test_command_policy.py tests/test_dynamic_js_gateway.py tests/test_dynamic_js_tools.py tests/test_script_model_view.py tests/test_script_replay.py
python -m pytest -q tests/test_workspace_*.py tests/test_export_*.py tests/test_progress*.py tests/test_script_feedback.py tests/test_long_run_replay.py tests/test_long_run_acceptance.py
python -m ruff check config services tests cli.py
git diff --check
```

临时目录隔离权限、令牌、历史、工作区、广播和审计数据；模型用 `FunctionModel`，交付和游戏请求用仓库已有测试替身。不得调用付费模型或写入服主实际配置。若确需改 Addon，先核实协议边界，再执行现有 `pnpm test`、`pnpm protocol:check` 与 `pnpm build`。

## 实机验收

**A10，当前未实机验证。** 使用经授权的两个独立测试存档 A、B（确认 UUID 不同），备份后关闭 `dev_mode`，仅 Riceawa 在管理员名单，Steve 是普通玩家。准备已授权的测试模型和隔离工作区；启用本轮所需工具。每组记录 Host / Addon 版本、角色、世界、实际命令、玩家所见、服务端回执和清理结果。

- [ ] **默认体验**：无差异文件启动，双人分别登录。Steve 从聊天栏和面板查背包、换会话、停止，尝试切换模型和写世界；确认只读成功、写入拒绝。管理员查询角色，仍无文件生成。未实机验证，缺少获授权的双人双存档环境及测试模型。
- [ ] **首次授权**：Riceawa 输入 `#perms user Steve role builder`，确认只写 Steve 的角色。Steve 不重登即可在新一轮切换模型并执行可核验的无害命令；重启后规则仍在。未实机验证，缺少获授权的双人双存档环境及测试模型。
- [ ] **存档隔离**：在 A 执行 `#perms world user Steve set mcai.command false`，查权并实际尝试。转到 B 仍允许，回 A 重连仍拒绝。确认 A 的 `#broadcast on` 不影响 B，改权回执不公开。未实机验证，缺少获授权的双人双存档环境及测试模型。
- [ ] **组合动作**：在 B 切换 Steve 到 `developer`，验证临时试玩和导出，尝试持久化应拒绝；管理员在测试存档发布并核对指定 ID，记录旧实例状态。未实机验证，缺少获授权的双人双存档环境及测试模型。
- [ ] **在线撤权与恢复**：运行中撤回 Steve 的脚本或工作区能力，检查未下发部分、草稿及真实回执。核对已登记实例、后续命令回调、原会话诊断。修复一次无效外部编辑并重载；在 A 用 `#perms world user Steve reset`、再用 `#perms user Steve reset` 分层恢复，清理测试部署与广播。未实机验证，缺少获授权的双人双存档环境及测试模型。

## 批次六：升级与交付（A9、A10）

- [x] 同步 `docs/configuration.md`、`docs/commands.md`、`docs/dynamic-js.md`、README、受影响的 Trellis 规范和 `CHANGELOG.md` 的 `Unreleased`。核验只恢复模型与恢复两项能力的示例、备份和回退条件。
- [ ] 对照 A1–A10 记录离线与实机证据，未通过项保持未勾选并注明原因。审查 diff、配置样例与实际发布范围；主题分支 PR 指向 `dev`，按仓库流程验收、合并和归档。A10 缺少获授权的双人双存档环境和测试模型，待实机验收后合并、归档并更新设计索引。
