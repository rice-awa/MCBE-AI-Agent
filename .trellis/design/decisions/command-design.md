# 游戏内命令设计：一套英文指令，按功能授权

当前用法见[游戏内命令](../../../docs/commands.md)，升级见[配置迁移指南](../../../docs/configuration.md#迁移游戏内命令)。保留 `AI 你好` 和 `@ai 你好`，用 `#` 开头的英文命令管理会话和模型。**服主不再配置命令节点。**

**现行命令。** 登录后可管理自己的会话、查看和切换模型；管理员用 `#broadcast on` 等命令管理当前世界广播。授权仍依赖 `auth.admins` 和 `dev_mode`。下文的 `#perms`、业务节点与权限文件属于第二阶段，尚未实现。

```text
#new
AI 帮我设计一个村庄
@ai 把广场改成喷泉
#list
#resume 2
#use main
#stop
```

第二阶段沿用这套命令，按[权限预设与按世界授权](../proposals/permissions.md)收紧普通玩家的模型切换和游戏命令执行权。`auth.admins`、功能开关和 `agent.command_denylist` 留在主配置。可选的 `configs/permissions.json` 只存授权差异。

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
| `#broadcast …` | 查看或修改当前世界的广播策略 | 当前仅管理员，第二阶段查 `mcai.broadcast` 和世界身份 |
| `#perms …` | 第二阶段开放查权、改权和重载 | 仅 `auth.admins`，开发模式不额外授予管理权 |

`new` 与旧 `clear` 都是开新会话，文字命令只保留 `new`，避免让人以为历史被删除。DDUI 的 `host.session.request` 仍支持 `clear`、`history` 等原有动作。`#stop` 不停用跨轮调度或持久部署。

### 广播只作用于当前世界

`#broadcast status`、`#broadcast on`、`#broadcast off`、`#broadcast player "Alex Wu" on` 和 `#broadcast reset` 沿用[当前语法](../../../docs/commands.md#管理员广播)。全局授予广播管理能力，只表示能在每个世界管理当地策略。广播文件按存档独立保存，不复制全局默认值。世界身份未就绪时不能查看或修改策略，聊天仅私发。

### 第二阶段示例：给 Steve 授权

名单内管理员在生存世界执行：

```text
#perms user Steve role builder
#perms world user Steve set mcai.command false
#perms check Steve mcai.command
```

第一条分配全局角色，第二条只在当前存档禁用游戏命令。第三条解释本世界个人拒绝覆盖了 `builder` 的允许。`#perms world user Steve unset mcai.command` 恢复继承。完整语法、重置范围与错误处理见[管理命令](../proposals/permissions.md#管理命令)。

## 开发者只登记一次命令

在 [`services/gateway/commands/`](../../../services/gateway/commands) 按功能组织定义，继续由 Gateway 负责解析和回复。以模型命令为例，第一阶段访问条件为「已登录」，接入节点权限后两条记录如下：

| 固定路径 | 简写 | 参数 | 用途 | 访问条件 | 处理函数 |
| --- | --- | --- | --- | --- | --- |
| `#model list` | `#models` | 无 | 查看可用实例 | `mcai.model` | `list_models` |
| `#model use` | `#use` | `name`：实例名 | 切换实例 | `mcai.model` | `use_model` |

**固定词只写在路径里，参数只声明一次。** 参数定义负责取值、校验和生成用法。相同访问条件可在组内共用。注册时检查重复路径、参数歧义、缺失处理函数和未知权限节点。每条命令都必须声明或继承访问条件；基础操作明确标为「已登录」，仅登录本身标为「公开」。

**每个动作最多声明一个可选简写。** 简写直接指向该动作，与完整命令共用参数校验、权限检查、处理函数和审计动作名。不为命令组或中间词设简写，不做模糊匹配。简写与其他简写或命令首词重名时，启动报错并指出冲突双方。

1. **SDK 识别首词。** 从清单提取 `#login`、`#help`、`#session`、`#stop`、`#model`、`#broadcast`，连同 5 个简写和聊天前缀 `AI`，通过现有 [SDK 注册入口](../../../services/gateway/commands)登记。第二阶段再增加 `#perms`。`@ai` 仍由钩子识别。不再展开整条路径的所有组合。
2. **Gateway 解析余下内容。** `#session`、`#model` 等简单组按固定词选动作；广播和权限命令就地处理带引号的玩家名，权限命令另解析世界范围，不为两组特殊语法造通用脚本语言。`#login` 直接取剩余密码，聊天正文不分词。缺参、多参、引号未闭合或未知子命令只返回该玩家可见的用法，绝不尝试执行父命令。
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

命令清单随进程固定。登录仍是唯一公开入口；本人会话、聊天、停止和帮助要求登录。`#model` 两个动作和简写共用 `mcai.model`；`#broadcast` 只管当前世界，按 `mcai.broadcast` 判定；`#perms` 只认 `auth.admins`。`mcai.command` 控制 AI 执行游戏命令，不影响玩家使用控制命令或 Host 发回复。

帮助、用法和执行共用 Host 权限判断。传入当前事件发送者和连接，复用后台解析的世界身份。命令参数中的玩家只是操作目标。执行前按最新授权复查；`permissions.watch_files` 只监听授权文件，热重载不重建路由。能力组合与撤权行为见[权限提案](../proposals/permissions.md#按实际动作授权)。

## 升级与验收

第一阶段移除命令树和自定义前缀，迁移步骤见[配置指南](../../../docs/configuration.md#迁移游戏内命令)。旧的 `AI 对话 …` 现在会当作聊天提交。旧全局广播不会自动分配给任何世界。

第二阶段不改聊天、会话、模型或广播的语法。普通玩家升级后默认不能切换模型或执行游戏命令，恢复示例与回退风险见[权限升级说明](../proposals/permissions.md#升级与回退)。

实施后的验收重点（**未实机验证**）：

- **路由与帮助**：清单中的示例都能解析回对应动作；普通消息、误拼、带空格的玩家名和登录密码中的 `@ai` 按上表处理。检查模型输入、历史、广播和审计均无密码。
- **简写与完整命令等效**：逐对核对 5 个简写的参数和权限。`#new` 只创建一个空会话，DDUI 只收到一次 `session.changed`；撤销 `mcai.model` 后，`#models` 和 `#use main` 不再显示，手动输入也会被拒绝。
- **隔离与撤权**：同一连接两名玩家分别登录，`#stop` 仅影响本人；同一玩家换世界后权限不同。撤权后旧帮助不能作为执行凭证，修改广播不影响另一世界，`mcai.*` 和开发模式均不能授予改权能力。
- **跨入口**：原生聊天和 DDUI 切换同一会话后状态一致；`#session new` 保留旧历史；禁用 `mcai.command` 后聊天可用，两个命令通道和 `ctx.cmd` 均不能绕过限制。
