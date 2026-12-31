# 游戏内命令设计：一套英文指令，按功能授权

当前用法见[游戏内命令](../../../docs/commands.md)，升级见[配置迁移指南](../../../docs/configuration.md#迁移游戏内命令)。保留 `AI 你好` 和 `@ai 你好`，用 `#` 开头的英文命令管理会话和模型。**服主不再配置命令节点。**

**第一阶段只重构命令。** 登录后可管理自己的会话、查看和切换模型；管理员用 `#broadcast global …` 操作现有全局广播。沿用 `auth.admins` 和 `dev_mode`，主配置只移除 `minecraft.command_tree`、`minecraft.chat_mentions`，不新增文件。下文的 `mcai.*` 节点、`#perms`、`#broadcast world …`、权限文件和热重载均为第二阶段提案，尚未实现。

```text
#new
AI 帮我设计一个村庄
@ai 把广场改成喷泉
#list
#resume 2
#use main
#stop
```

建议采用[节点权限提案](../proposals/permissions.md)的授权规则，替换其中的命令树拆分、别名热重载和中英双语语法。第二阶段计划将配置从提案中的三份减到两份：`config.json` 管服务与功能开关，`configs/permissions.json` 管授权和命令黑名单。不引入 `commands.json`，也不再推进命令语言包提案。

## 为什么不再让服主维护命令树

旧版的 `compile_command_tree` 处理当时的示例配置时，11 种动作会展开成 **119 个 SDK 匹配前缀**。仅恢复会话就有 2 个根词 × 4 个会话词 × 4 个恢复词 = 32 种写法。问题不在匹配耗时，而在于同一条命令有多处定义：

- [配置模型](../../../config/settings.py)和示例各写一棵树，另有 `SUPPORTED_COMMAND_TYPES`，新增动作还要修改分发分支。
- [处理器](../../../services/gateway/command_handlers.py)再次解析会话和广播别名。例如只从 `resume.aliases` 删除 `switch`，`AI conv switch 2` 仍可命中父节点，再被 `_CONVERSATION_ALIASES` 解释为恢复会话。
- [连接钩子](../../../services/gateway/hook.py)重新推导聊天前缀和帮助词。帮助按树展示，执行却另查权限，普通玩家也能看到不能用的广播命令。

| 选择 | 服主要维护什么 | 判断 |
| --- | --- | --- |
| 把树原样移到 `commands.json` | 节点、类型、别名、参数提示、说明 | 主配置变短了，仍要校验冲突、热切换整棵树 |
| 内置动作，配置里只写 `动作 → 触发词` | 一张改名表 | 适合必须避让其他机器人的服务器；仍要处理冲突、欢迎语和登录脱敏 |
| **代码内置英文命令，授权独立** | **只维护谁能做什么** | 当前首选。代价是服主不能自行改名，新增命令随 Host 版本发布 |

### 其他对话项目怎么做

| 参考 | 可复用的做法 | 在本项目怎么取舍 |
| --- | --- | --- |
| [AstrBot · 指令组和权限过滤](https://docs.astrbot.app/dev/star/guides/listen-message-event.html) | 在处理函数旁声明命令、分组和权限过滤条件 | 把用法和处理函数放在一起。权限条件引用业务能力，不把管理员身份写死在函数里 |
| [Gemini CLI · SlashCommand 定义](https://github.com/google-gemini/gemini-cli/blob/main/packages/cli/src/ui/commands/types.ts) | 同一命令对象声明名称、说明、动作和子命令 | 让路由和帮助读取同一份定义；本项目入口少，用显式清单即可，无需插件发现机制 |
| [OpenClaw · 聊天命令](https://docs.openclaw.ai/tools/slash-commands)与[命令授权](https://docs.openclaw.ai/gateway/security/access-control) | Gateway 处理独立命令，区分正文中的命令示例和可执行请求，并检查发送者资格 | 只执行消息开头的控制命令。不引入正文内联指令，也不把被拒绝的命令转给模型 |

## 常用操作可以直接简写

输入 `#new` 就能开始一段空对话，旧对话仍可用 `#list` 找到。记得编号时，直接发 `#resume 2` 就能切回去。

| 简写 | 完整命令 | 用途 |
| --- | --- | --- |
| `#new` | `#session new` | 新开对话，保留历史 |
| `#list` | `#session list` | 查看自己的对话编号 |
| `#resume <id>` | `#session resume <id>` | 按编号恢复对话 |
| `#models` | `#model list` | 查看可用模型实例 |
| `#use <name>` | `#model use <name>` | 切换模型实例 |

`#help` 把简写和完整命令放在同一行，例如 `#new（#session new）— 新开对话`。第二阶段没有 `mcai.model` 时，模型命令和简写一起隐藏。广播和改权仍用完整命令，让操作者看清作用范围。

### 完整命令与权限（两阶段对照）

命令关键字按下表拼写，控制命令使用小写英文，`AI` 保留大写。玩家名、模型实例名、密码和聊天正文保留原文；帮助和错误提示仍可用中文。`＠ai` 视为 `@ai` 的输入法变体，提及不区分大小写。

| 输入 | 行为 | 条件 |
| --- | --- | --- |
| `#login <password>` | 登录或恢复登录；已登录时不重复签发 | 唯一免登录命令 |
| `AI <text>`、`@ai <text>` | 发起聊天；提及仍可出现在句中 | 已登录 |
| `#help`、`#help session` | 查看可用入口或某一组的用法，组名省略 `#` | 已登录，按当前权限过滤 |
| `#session list` | 列出本人的会话编号 | 已登录 |
| `#session new` | 新建空会话，保留旧会话 | 已登录 |
| `#session resume <id>` | 恢复本人指定正整数编号的会话 | 已登录 |
| `#stop` | 取消本人正在运行和排队的请求，保留当前会话 | 已登录 |
| `#model list`、`#model use <name>` | 列出、切换实例；`#model use list` 也能选择名为 `list` 的实例 | 已登录，第二阶段查 `mcai.model` |
| `#broadcast <scope> …` | 查询、修改广播策略 | 管理员且仅 `global`，第二阶段按范围查 `mcai.broadcast` |
| `#perms …` | 第二阶段开放查权、改权和重载 | `mcai.permissions`，仅全局玩家直接授权 |

`new` 与旧 `clear` 都是开新会话，文字命令只保留 `new`，避免让人以为历史被删除。DDUI 的 `host.session.request` 仍支持 `clear`、`history` 等原有动作。`#stop` 不停用跨轮调度或持久部署。

### 广播必须写明作用域

当前只支持 `global`。以下 `world` 命令和继承行为属于第二阶段提案。

```text
#broadcast world status
#broadcast world all on
#broadcast world player "Alex Wu" off
#broadcast world reset
#broadcast world inherit
#broadcast global status
#broadcast global all off
```

`world` 和 `global` 都支持 `status`、`all on|off`、`player <name> on|off`、`reset`。`status` 同时显示开关和名单，省去 `list`。`player … off` 只从指定名单移除玩家，不覆盖 `all on`。`reset` 关闭并清空所选范围，只有 `world inherit` 删除本世界覆盖、恢复继承。旧的全服行为对应 `global`，不把省略范围解释成全局修改。

### 第二阶段示例：服主如何给 Steve 授权

目标：Steve 在创造世界能让 AI 执行游戏命令，在生存世界不能执行游戏命令，仍能聊天和查询。服主先在权限文件里给自己直接授予 `mcai.permissions`，再进入生存世界操作。假设 `builder` 尚未创建，Steve 没有其他覆盖规则：

```text
#perms world
#perms global group builder create
#perms global group builder parent add default
#perms global group builder weight 10
#perms global group builder set mcai.command true
#perms global user Steve join builder
#perms group builder set mcai.command false
#perms check Steve mcai.command
```

最后一条应解释：`Steve · 本世界 · mcai.command：拒绝。命中本世界 builder 的 false，覆盖全局 builder 的 true。` 修改回执同时显示目标、作用域、世界 UUID（如适用）和实际结果。

- `#perms world` 查看当前 UUID。省略 `global` 的授权修改只作用于当前世界；UUID 未知时拒绝，绝不改写全局。建组、改父组和权重必须显式写 `global`。
- 用户和组都用 `set <node> true|false` 或 `unset <node>`。`false` 是明确拒绝，`unset` 是删除本层设置、重新继承。用户用 `join` / `leave` 增删本层成员关系，父组用 `parent add` / `parent remove`。
- `#perms tree`、`#perms group list`、`#perms user Steve info` 用于查询。`#perms reload` 只重载权限文件。任何游戏内写法都不能授予或撤销 `mcai.permissions`，也不能编辑黑名单。

## 开发者只登记一次命令

在 [`services/gateway/commands/`](../../../services/gateway/commands) 按功能组织定义，继续由 Gateway 负责解析和回复。以模型命令为例，第一阶段访问条件为「已登录」，接入节点权限后两条记录如下：

| 固定路径 | 简写 | 参数 | 用途 | 访问条件 | 处理函数 |
| --- | --- | --- | --- | --- | --- |
| `#model list` | `#models` | 无 | 查看可用实例 | `mcai.model` | `list_models` |
| `#model use` | `#use` | `name`：实例名 | 切换实例 | `mcai.model` | `use_model` |

**固定词只写在路径里，参数只声明一次。** 参数定义负责取值、校验和生成用法。相同访问条件可在组内共用。注册时检查重复路径、参数歧义、缺失处理函数和未知权限节点。每条命令都必须声明或继承访问条件；基础操作明确标为「已登录」，仅登录本身标为「公开」。

**每个动作最多声明一个可选简写。** 简写直接指向该动作，与完整命令共用参数校验、权限检查、处理函数和审计动作名。不为命令组或中间词设简写，不做模糊匹配。简写与其他简写或命令首词重名时，启动报错并指出冲突双方。

1. **SDK 识别首词。** 从清单提取 `#login`、`#help`、`#session`、`#stop`、`#model`、`#broadcast`，连同 5 个简写和聊天前缀 `AI`，通过现有 [SDK 注册入口](../../../services/gateway/commands)登记。第二阶段再增加 `#perms`。`@ai` 仍由钩子识别。不再展开整条路径的所有组合。
2. **Gateway 解析余下内容。** `#session`、`#model` 等简单组按固定词选动作；广播和权限组就地处理作用域和带引号的玩家名，不为两组特殊语法造通用脚本语言。`#login` 直接取剩余密码，聊天正文不分词。缺参、多参、引号未闭合或未知子命令只返回该玩家可见的用法，绝不尝试执行父命令。
3. **业务动作决定能否执行。** 登录以外统一走 [`ensure_authenticated`](../../../services/gateway/auth.py)。传入 `connection_id` 和事件 `sender`，第二阶段再由 Host 补充可信世界 UUID。帮助用同一访问条件筛选到具体作用域；执行前按最新权限和实际参数再查。当前版本由分发入口复用 `is_admin`，处理函数不再解析别名。
4. **结果按原入口返回。** 聊天命令通过[现有交付路径](../../../services/gateway/delivery.py)回复本人。DDUI 继续传结构化动作，不拼命令字符串；两者复用业务判断和会话切换语义，切换成功只发一次 `session.changed`。欢迎语的 `{help_command}` 取自清单。

例如要新增 `#model current` 来查看当前实例，只需在模型组登记路径、用途和处理函数，沿用该组条件并补测试。无需改 SDK 前缀、配置示例、类型白名单、总分发分支或帮助模板。

### 混合输入的路由规则

保留提及优先，**登录凭据是例外**。先隔离登录输入，避免密码里的 `@ai` 把整条消息送进聊天、历史或广播。含登录口令的误用只提示正确用法，不回显参数；旧登录词只用于敏感信息识别，不作为可执行别名。

| 输入 | 唯一结果 |
| --- | --- |
| `#login abc@ai123` | 整段密码只交给认证逻辑 |
| `@ai #login abc` | 拦下疑似凭据，不调用模型、也不执行登录 |
| `@ai #stop 是什么意思` | 聊天，不取消请求；去掉提及后不再解析命令 |
| `@ai AI 你好` | 去掉提及和开头的 `AI`，提交 `你好` |
| `#new 你好` | 提示 `#new` 不接受参数，不新建会话，也不提交聊天 |
| `@ai #new 怎么用` | 聊天，不新建会话 |
| `#session resume abc` | 提示 `#session resume <id>`，不切换、不调用模型 |
| `stop`、`#stopwatch`、`#news`、`AI你好` | 普通消息，不触发 Agent；仍尝试恢复登录 |

## 第二阶段：如何接入新权限系统

**命令路径、业务操作、权限节点各有用途。** `#model use main` 选择业务操作，由 `mcai.model` 控制；`mcai.command` 只控制 AI 执行 Minecraft 命令。禁止 `mcai.command` 的玩家仍可使用 `#session`、`#stop`，也不影响 Host 发送回复。不要按路径生成 `mcai.session.resume` 等新权限。

| 操作 | Host 判定 |
| --- | --- |
| 模型列表与切换 | 都查 `mcai.model`。撤权后清除非默认选择；已排队的非默认请求执行前拒绝并提示，不悄悄换模型 |
| 本世界广播 | 需要可信 UUID 和本世界有效的 `mcai.broadcast`。首次修改复制全局策略，只写该 UUID |
| 全局广播 | 全局允许且本世界未拒绝。仅世界获权者的 `#help broadcast` 不显示 `global`，手输也不能执行 |
| 管理权限 | `mcai.permissions` 不从组、世界或 `mcai.*` 继承。写入前复核操作者与文件版本，落盘成功才发布新快照。改权不注册成模型工具 |
| AI 执行游戏命令 | `run_command` 两个通道都检查 `mcai.command` 和黑名单；`ctx.cmd` 另查 `mcai.script` 与 `allow_commands`。工作区、脚本和组合操作沿用[原权限边界](../proposals/permissions.md#2-哪些操作需要哪些权限) |

以广播为例，清单中的访问条件应引用同一个业务判断：给定操作者和 `world` 或 `global`，返回是否允许及原因。生成帮助时分别询问两个范围；执行时只查请求的范围，在写入前复核。不要在帮助里另写一套全局与世界的优先级。

世界身份从 `READY_V2` 后的连接绑定获取。命令参数中的玩家名只能指定操作目标，不能替代发送者。若存在世界覆盖而 UUID 未知，受影响的操作暂拒；基础聊天、本人会话和停止、显式全局改权仍可用。身份查询放在后台，钩子不等待桥请求。授权优先级、`dev_mode`、在线撤权和审计沿用权限提案，命令层不再实现一套规则。

命令清单随进程固定。`watch_files` 只监听权限文件；坏文件保留上次有效快照，首次加载失败则不启动。在线改权后下一次帮助和执行都读取新权限，不重建 SDK 注册表，也不要求重新登录。

## 升级与验收

这是一次**命令语法变更**。第一阶段一次切换命令，不同时运行两套路由。以下授权迁移、节点撤权和世界级验证等到第二阶段，第一阶段回退只需恢复匹配的 Host、Addon 和旧配置。

1. **先做配置预检。** 备份旧配置，列出自定义命令、缺失入口和提及标记。默认树与默认提及可直接移除；有定制时先让服主确认影响，尤其是以前靠删除入口限制的功能。新版本遇到残留 `minecraft.command_tree` 或 `minecraft.chat_mentions` 时给出迁移指引，不静默忽略。这里取代权限提案中保留旧命令树的兼容策略；第二阶段才将原有管理员、普通玩家能力和黑名单按[权限迁移方案](../proposals/permissions.md#6-升级与验收)迁移，不自动授予改权能力。
2. **公告新写法。** `#登录` → `#login`，`AI 对话 list` → `#session list`，`切换模型 main` → `#model use main`，`#广播 全服 on` → `#broadcast global all on`。特别提醒：切换后 `AI` 后面都是正文，旧 `AI 对话 …` 会当作聊天提交。同步更新 Addon 登录提示、会话错误提示、帮助、使用文档和实机脚本；进度与脚本反馈的脱敏规则覆盖新旧登录词。
3. **切换和回退。** 先对比迁移前后各玩家的有效权限，再启用新版本。回退时恢复匹配的 Host、Addon 和旧配置，保留权限文件与审计。旧版无法表达世界级拒绝，回退会放宽权限时先关闭相应功能。

实施后的验收重点（**未实机验证**）：

- **路由与帮助**：清单中的示例都能解析回对应动作；普通消息、误拼、带空格的玩家名和登录密码中的 `@ai` 按上表处理。检查模型输入、历史、广播和审计均无密码。
- **简写与完整命令等效**：逐对核对 5 个简写的参数和权限。`#new` 只创建一个空会话，DDUI 只收到一次 `session.changed`；撤销 `mcai.model` 后，`#models` 和 `#use main` 不再显示，手动输入也会被拒绝。
- **隔离与撤权**：同一连接两名玩家分别登录，`#stop` 仅影响本人；同一玩家换世界后权限不同。撤权后旧帮助不能作为执行凭证，只有世界权限的人不能写全局广播，`mcai.*` 不能改权。
- **跨入口**：原生聊天和 DDUI 切换同一会话后状态一致；`#session new` 保留旧历史；禁用 `mcai.command` 后聊天可用，两个命令通道和 `ctx.cmd` 均不能绕过限制。
