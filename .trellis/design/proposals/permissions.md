# 节点权限与配置拆分设计：全局授权，按世界覆盖

**状态：设计提案，尚未实现。** 当前版本仍使用 [配置说明](../../../docs/configuration.md) 和 [游戏内命令](../../../docs/commands.md) 中的单文件配置与管理员名单。

> **实施顺序更新：** 先按[游戏内命令设计](../decisions/command-design.md)移除命令树，随后再接入本文的授权规则。下文保留原草案供对照；其中 `commands.json`、命令树热重载、双语命令及相应迁移与验收条款由英文命令方案取代。权限阶段只新增 `configs/permissions.json`。

Steve 是建筑组成员。服主希望他能在创造世界用 AI 执行命令，但在生存世界仍能聊天、查背包，不能让 AI 执行命令。配置一次全局建筑组，再在生存世界给该组设置 `mcai.command: false` 即可。Steve 不必重新登录，其他世界也不需要复制一份权限表。

第一版按**功能**授权，不为每条 Minecraft 命令、每个模型实例或每个工具建节点。借鉴 LuckPerms 的[用户、组和三态权限](https://luckperms.net/wiki/Usage)、[上下文](https://luckperms.net/wiki/Context)与[文件监听](https://luckperms.net/wiki/Configuration#watch-files)，由 Python Host 本地判定，不引入独立权限服务器。下文的优先级是本项目的约定。

## 1. 服主维护三份配置

| 文件 | 负责什么 | 生效时间 |
| --- | --- | --- |
| `config.json` | 登录认证、模型、服务、工具总开关、存储、日志，以及两个文件的路径 | 重启 Host |
| `configs/commands.json` | 玩家怎么触发功能：`command_tree`、`chat_mentions`、别名、用法与说明 | 保存自动加载，或手动重载 |
| `configs/permissions.json` | 谁能使用功能：权限组、玩家、世界覆盖，以及 Host 统一执行的 `command_denylist` | 游戏内修改成功即生效；也可保存文件或手动重载 |

路径相对 `config.json` 所在目录解析。`configs/` 存运维配置，现有 `config/` 继续存 Python 模块与模板。主配置只增加以下引用（片段）：

```json
{
  "minecraft": {"commands_file": "configs/commands.json"},
  "permissions": {"file": "configs/permissions.json"},
  "watch_files": true
}
```

`watch_files` 只控制这两份外部文件的自动监听，不影响游戏内改权或显式重载。密钥、登录密码仍在 `.env`，权限文件不保存 JWT。工具是否安装、是否全局启用仍由主配置决定。

### 命令树只负责路由

把原 `minecraft.command_tree` 和 `minecraft.chat_mentions` 原样移入 `commands.json`。下面只展示两个节点；完整模板还保留登录、AI 对话及其子节点、模型切换、停止和帮助。

```json
{
  "chat_mentions": ["@ai", "＠ai"],
  "command_tree": {
    "broadcast": {
      "aliases": ["#广播", "#broadcast"],
      "type": "broadcast",
      "description": "管理 AI 消息广播"
    },
    "permissions": {
      "aliases": ["#权限", "#perms"],
      "type": "permissions",
      "description": "管理权限组和玩家授权"
    }
  }
}
```

节点 key 是稳定 ID，`aliases` 负责匹配，`type` 选择业务动作。新增 `permissions` 类型纳入 Host 支持列表。**不在命令树里填授权规则**：把 `#广播` 改叫 `#公告` 不应改变权限，同一功能从 DDUI 或工具进入也要做同一判断。

### 一份权限表，世界只写差异

以下示例展示配置完成后的效果。发布的模板中 `users` 和 `worlds` 均为空，不能预设任何玩家为服主。`9d511343-731e-4934-9e81-3942702a3b68` 代表生存存档，实际使用时换成自己的世界 UUID。

```json
{
  "default_group": "default",
  "groups": {
    "default": {"weight": 0, "permissions": {"mcai.model": true}},
    "builder": {
      "weight": 10, "parents": ["default"],
      "permissions": {"mcai.command": true}
    },
    "developer": {
      "weight": 50, "parents": ["builder"],
      "permissions": {"mcai.workspace": true, "mcai.script": true}
    },
    "moderator": {"weight": 60, "permissions": {"mcai.broadcast": true}},
    "admin": {"weight": 100, "permissions": {"mcai.*": true}}
  },
  "users": {
    "Riceawa": {"groups": ["admin"], "permissions": {"mcai.permissions": true}},
    "Steve": {"groups": ["builder"]},
    "Alex": {"groups": ["developer"], "permissions": {"mcai.script": false}}
  },
  "worlds": {
    "9d511343-731e-4934-9e81-3942702a3b68": {
      "groups": {"builder": {"permissions": {"mcai.command": false}}},
      "users": {"Alex": {"permissions": {"mcai.command": true}}}
    }
  },
  "command_denylist": ["stop", "reload", "kick", "op", "deop", "permission", "whitelist", "allowlist"]
}
```

- 所有已登录玩家都有默认组。`groups` 可多选；组定义、权重和继承关系只在全局维护。世界内可以覆盖已有组的节点，或给玩家追加仅在本世界生效的组和直接权限。移除世界成员关系不会移除全局成员关系；要收回全局能力，写本世界的 `false`。
- 玩家名沿用 `auth.admins` 的去首尾空白、`casefold` 匹配，保留展示名。同一作用域内归一化后重名报错。组名与节点名使用小写稳定标识。拒绝未知节点、缺失的组、重复键、非布尔授权、无效 UUID 和循环继承；错误指出文件、字段及冲突链。
- `command_denylist` 是所有世界共用的命令限制，不是玩家权限。保留现有[命令策略](../../../services/agent/command_policy.py)对大小写、前导斜杠、复合命令和嵌套 `execute … run` 的检查。游戏内加组或授予通配符不能改写这份名单。

## 2. 哪些操作需要哪些权限

登录继续由 [Gateway 认证入口](../../../services/gateway/auth.py) 负责。JWT 证明玩家身份，不缓存组或节点。登录后，基础聊天、只读查询、自己的会话与 `#stop` 保持原行为；帮助只展示当前可用的命令。

| 节点 | 控制的功能 | 边界 |
| --- | --- | --- |
| `mcai.model` | 列出并切换 provider 实例 | 无权限仍能用默认实例聊天；撤权后清除非默认选择，排队中的非默认请求在执行前拒绝并提示，不偷偷换模型 |
| `mcai.broadcast` | 查看和修改广播策略 | 本世界授权只能管理本世界；全局操作另查全局授权 |
| `mcai.command` | 让 AI 通过 `run_command` 执行游戏命令 | `server`、`addon` 两个通道都检查；不包括 Host 自己发送回复和协议消息 |
| `mcai.workspace` | 工作区读写、预检、导出 | 写入仍需校验文件版本，导出仍受导出开关与服务层检查约束 |
| `mcai.script` | 动态 JS 执行、订阅、调度、部署及诊断 | 只授给可信人员；保留脚本准入、预算、归属和审计 |
| `mcai.permissions` | 跨世界查询和修改权限、重载配置 | 仅接受全局玩家直接显式授权，不能从组、世界或 `mcai.*` 获得 |

`mcai.*` 只包含上表前五项。管理权限可以给自己或他人授予全部业务能力，因此单独保留给服主；增删 `mcai.permissions` 只能编辑本地文件，游戏内不能转授。`dev_mode` 保持现有开发绕过语义，仍不能越过全局功能开关和命令限制。

**组合操作按实际效果检查。** `run_workspace(check_only=true)` 只需工作区权限，实际运行或持久部署同时需要工作区和脚本权限。预检仍遵守现有工具启用条件。可用的 `ctx.cmd` 还要同时通过脚本权限、命令权限、`allow_commands` 和黑名单；持久工作区工程不新增 Host 命令通道。脚本拥有行为包能力，禁止 `mcai.command` 并不能把 JS 变成只读沙箱，见[动态 JS 指南](../../../docs/dynamic-js.md)。

**广播的影响范围要和权限一致。** 当前 [BroadcastPolicy](../../../services/gateway/broadcast.py) 保存一份全局策略。保留 `#广播 全服 …` 等原有写法和全局含义：要求全局允许，且当前世界未拒绝。新增 `#广播 本世界 …`，只改当前 UUID 对应的策略。广播状态仍写 `storage.broadcast_file`，保留原 `all`、`players` 作为全局默认值，增加可选 `worlds`。本世界首次修改从全局策略复制一份；`本世界 重置` 表示关闭本世界广播，`本世界 继承` 才删除覆盖。仍在提交时选定策略，只广播成功轮次。

## 3. 一次权限判断怎样得出结果

### 先确定玩家与存档

以当前事件的 `sender` / 显式 `player_name` 及 `connection_id` 为准。`READY_V2` 后复用 [get_world_identity](../../../services/gateway/agent_gateway.py) 返回并校验的 UUIDv4，与工作区、任务进度共用同一个连接级解析结果。连接断开时丢弃绑定，重连重新解析。钩子内不等待桥请求，身份查询放到后台任务。世界名、维度、工作区导出 `server_id` 和模型参数都不是授权依据。

- **已知 UUID，但没有该世界条目**：使用全局规则。存档复制若保留 `mcbe_agent:world_id`，副本会命中同一覆盖，见[世界身份排查](../../../docs/troubleshooting.md)。
- **UUID 尚不可用**：存在世界覆盖时不能假设当前世界无限制。暂拒受世界规则影响的操作，提示稍后重试；基础聊天、停止自己的请求和全局权限管理仍可用。没有任何世界覆盖时，原本无需世界身份的操作照常使用全局规则。工作区与进度仍要求可信 UUID。存在广播世界策略时，身份未知不额外广播。

### 再按固定顺序找规则

`true` 明确允许，`false` 明确拒绝，删除设置表示继续继承。除独立的管理节点外，对每个业务节点执行以下顺序：

1. **先查当前世界，再查全局。** 当前世界只查当地写明的规则和当地新增成员关系带来的授权。世界组覆盖适用于玩家直接或间接所属的组。普通全局成员关系只用于判定这些覆盖是否适用，不把未覆盖的全局值提前到世界层。
2. **同一作用域先查精确节点，再查 `mcai.*`。** 同一键先查玩家直接设置，再查组。例：本世界的 `mcai.*: false` 能关掉全局的 `mcai.command: true`；同世界再给该玩家精确允许即可例外放行。
3. **同一键的组冲突**：每个直接组先查自身，有值就不再向它的父组取值；否则递归求父组结果。多个同级候选按对应组的 `weight` 从高到低选择，缺省为 0，同权重拒绝优先。默认组作为其他组均未命中时的补充。世界新增的组沿用全局定义，先应用本世界对应组的覆盖。
4. 没有匹配规则则拒绝。记录命中的作用域、节点、玩家或组、继承路径和配置版本。调用方再检查全局开关、目标归属、文件版本与预算；区分“节点允许”和“这次操作可执行”。

| 按示例查询 | 生存世界 | 其他无覆盖世界 |
| --- | --- | --- |
| Steve 的 `mcai.command` | 拒绝：本世界 `builder` | 允许：全局 `builder` |
| Alex 的 `mcai.command` | 允许：本世界玩家直接例外 | 允许：`developer → builder` |
| Alex 的 `mcai.script` | 拒绝：全局玩家直接设置 | 同样拒绝；取消该设置后继承 `developer` |
| Riceawa 的 `mcai.permissions` | 允许：全局直接授权 | 同样允许；仅加入 `admin` 不够 |

## 4. 游戏内管理与文件热重载

`#权限` 与 `#perms` 是同一个管理入口。**不带作用域的修改默认只作用于当前世界**；跨世界生效必须写 `全局`。建组、改继承与权重只接受全局形式。玩家名含空格时使用双引号。`检查` 默认解释当前世界下的实际结果。

以下从尚未创建 `builder` 的配置开始。服主在生存世界操作，先建立全局权限组，再测试本世界的例外与撤销：

```text
#权限 当前世界
#权限 全局 组 创建 builder
#权限 全局 组 builder 继承 default
#权限 全局 组 builder 权重 10
#权限 全局 组 builder 设置 mcai.command true
#权限 全局 用户 Steve 加组 builder
#权限 组 builder 设置 mcai.command false
#权限 用户 Steve 设置 mcai.command true
#权限 用户 Steve 取消 mcai.command
#权限 检查 Steve mcai.command
#权限 重载
```

检查结果：`Steve · 9d511343-731e-4934-9e81-3942702a3b68 · mcai.command：拒绝。命中本世界 builder，覆盖全局 builder 的允许规则。`

`取消` 只删除指定作用域的直接设置，`移组` 只删除该层成员关系。提供 `树`、`组 列表` 和 `用户 <玩家> 信息` 查看可用节点和来源。每次写入回显目标、作用域和实际生效结果；不把改权命令注册为模型工具。

### 同一文件只有一份生效状态

- **游戏内修改**：沿用广播存储的串行更新模式。写入前复核操作者权限与磁盘版本；发现文件已被外部编辑，先重载并要求重试，不能用旧内存覆盖文件。校验候选内容后，同目录临时文件写入并原子替换，成功后才发布新的内存快照。写入失败不报成功。单个 Host 管理同一份配置，不承诺多进程协同写入。
- **外部保存与手动重载**：监听目录中的目标文件，合并编辑器连续写入和重命名事件。一次重载先解析、校验并编译全部涉及的文件，再整体切换。自身写回不重复应用。坏 JSON、文件丢失、重复命令前缀或继承环都保留上次有效版本，报告文件和字段；首次启动没有可用版本则在监听前失败。坏文件期间拒绝游戏内覆盖写入，修正后可自动恢复。
- **命令树切换**：复用 [compile_command_tree](../../../services/gateway/settings_map.py) 的深度优先与最长前缀规则。通过 Host 持有的可替换注册表适配层使用 SDK 公开解析接口，不改 SDK 私有字段。命令匹配、`@ai` 提及与聊天前缀、帮助及欢迎语中的帮助别名一起更新；每条消息只使用一版路由。保留提及优先、登录入口和本人停止入口，拒绝使必要入口不可达的新配置。
- **可追溯性**：记录操作者或文件来源、改动作用域、目标、旧值、新值、版本和结果。拒绝执行时记录节点与原因，不写密码、JWT、脚本源码或整份配置。

## 5. 在线改权对已有请求的影响

Gateway 和 Agent 共用一个 Host 权限服务。模型请求前按当前权限筛选可见工具和 Skill；执行前按实际参数再查，不信任模型看到的旧工具列表。入口包括原生聊天、DDUI 的 `host.*`、Harness 文件工具和后台脚本诊断。不要把权限再压回一个 `is_admin` 布尔值。

| 改权时刻 | 生效边界 |
| --- | --- |
| 已排队或模型已选好工具 | 排队任务开始时重查；下一次模型请求更新工具与指南。撤权后即使模型提交旧调用也要拒绝 |
| 正在编译、提交草稿或准备导出 | 先在昂贵操作前检查，再在下发、落盘或发布产物前复核；失权则停止未提交部分并保留草稿 |
| 请求已发往游戏 | 保留真实回执或未知状态，不声称撤回已发生的世界改动，不自动重试 |
| 已登记个人调度或世界部署 | 撤权限制新操作，不自动删除或停用旧实例；向服主提示需另行核查、停用。新的 `host.command.request` 仍逐次鉴权 |
| 恢复进度或后台诊断 | [进度存储](../../../services/agent/progress/store.py) 从比较管理员标记改为比较该玩家在该世界的有效能力集合；无关玩家改权不影响恢复。旧进度无法证明等价时不恢复。脚本诊断还要复核原连接、世界、玩家与会话归属 |

## 6. 升级与验收

**升级不改变旧服权限。** 未配置外部路径时继续读取原来的内联字段；同一项同时指定外部文件和内联值时报冲突，不做隐式合并。新安装由 `python cli.py init` 从三份示例生成缺失文件，不覆盖已有配置。本地 `commands.json`、`permissions.json` 不入库。

迁移时先备份，再原样复制命令树、提及标记和黑名单。在新命令树中追加 `permissions` 节点，别名冲突时由服主另选名称。旧服普通玩家原有模型切换和 `run_command` 能力映射到默认组，原 `auth.admins` 成员映射到管理组；继续服从原工具总开关。**不自动授予新增的改权能力**，由服主在文件中给自己显式设置。先离线校验并对比新旧有效权限，再将主配置的 `minecraft.command_tree`、`minecraft.chat_mentions`、`auth.admins`、`agent.command_denylist` 换成文件引用。回退前保留新文件和审计，恢复旧主配置并重启；旧版本不能表达世界例外，若回退会重新放开已撤销的能力，先关闭相关全局功能。

以下是实现后的验收条件，**未实机验证**：

| 场景 | 通过标准 |
| --- | --- |
| 权限解析 | 示例矩阵、同权重冲突、通配符、世界加组、删除后继承均有确定结论；错误配置指出具体冲突 |
| 多世界与多玩家 | 同名玩家在两个世界结果不同；同连接两名玩家不串权；断线重连重新绑定；未知世界不能绕过当地拒绝 |
| 在线改权 | 文件保存和游戏内修改均无需重启、重新登录；模型实际收到的工具与执行结果一致，撤权后下发前拦截；写失败不改变有效值 |
| 命令重载 | 更换别名后旧别名失效，新别名、帮助和提及剥离同步；重复前缀加载失败时旧路由仍完整可用 |
| 跨入口与组合操作 | `server`、`addon`、`ctx.cmd` 服从同一黑名单；只有工作区权限时不能执行脚本；本世界广播管理不能改变另一世界或全局策略 |
| 升级 | 旧单文件仍可启动；迁移前后既有用户能力一致；新服默认组不获得命令或脚本执行权 |
