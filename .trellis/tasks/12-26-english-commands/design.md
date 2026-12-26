# 技术设计：一个动作，一份定义

## 本轮边界

命令属于 Gateway，英文拼写不是 Agent、DDUI 或权限系统的接口。Host 内置一份清单，SDK 负责整词前缀匹配，Gateway 解析动作与参数。沿用现有会话、模型和广播业务，不引入插件扫描、动态路由、通用命令语言或第二套权限表。

| 现有位置 | 改动责任 |
| --- | --- |
| `config/settings.py`、`config.example.json` | 删除 `CommandNode`、默认树、`SUPPORTED_COMMAND_TYPES`、提及配置及旧校验。修正现有旧配置错误中引导使用命令树的文字 |
| `services/gateway/commands/`（新增） | 集中声明固定路径、可选简写、参数、用途、访问条件与处理函数。由同一清单产生首词索引、动作匹配与帮助 |
| `services/gateway/settings_map.py`、`server.py` | 启动时构建一次索引，由公开 `CommandRegistry` 接收首词。移除 `compile_command_tree` 及别名展开；保留其他 SDK 设置映射 |
| `services/gateway/hook.py` | 过滤外部发送者、判定登录和提及、分派 SDK 已匹配的入口；不再从树推断聊天词或帮助词 |
| `services/gateway/command_handlers.py` | 保留登录、会话、停止、模型、广播与下行交付；去掉按字符串类型逐层分支、第二套别名和手写用法。处理函数接收校验后的业务参数 |
| `services/gateway/business.py`、`services/agent/application.py` | 核对 DDUI 与原生聊天的内部会话动作、切换事件和失败提示。结构化调用不经过文字解析器 |

## 从一个输入到一次执行

以 `#resume 2` 为例：SDK 匹配 `#resume`，余下内容为 `2`。入口索引直接定位 `#session resume` 的定义。完整写法先匹配 `#session`，再用子词 `resume` 定位**同一个定义**。两条路径只解析一次编号，调用同一个 `session(action="resume", …)`，成功后沿用当前玩家的切换通知。不要把简写拼回字符串再走一次消息钩子。

- 本期 SDK 登记 12 个整词入口：`AI`、`#login`、`#help`、`#session`、`#model`、`#stop`、`#broadcast`、`#new`、`#list`、`#resume`、`#models`、`#use`。提及不登记。SDK 中首词标识与 Host 业务动作分开，不能让简写覆盖帮助的规范路径。
- 每个动作至多一个简写，只允许完整叶子动作拥有简写。不同动作共用组首词是合法的；重复完整路径、简写相互冲突或占用根词、参数分支歧义、缺少访问条件或回调都在监听前报错，指明冲突路径。
- 只对固定命令词做匹配，不转换密码、消息、实例名和玩家名的大小写。无参命令拒绝尾随内容。`resume` 先校验正整数，再交会话层按本人编号查找。`use` 取剩余实例名精确匹配，包括名为 `list` 的实例。广播只接受 `global`，带空格的玩家名须配对双引号；空名称、缺开关及多余词都拒绝。
- `#help` 展示聊天方式和有权使用的动作；`#help session` 等按组过滤。简写与完整命令并排，参数提示从同一声明生成。无权玩家直接请求广播帮助也看不到名单和管理用法。仅向发起者回复，经 `services/gateway/delivery.py` 或 SDK delivery 分片。

## 输入如何判定

`READY_V2` 后以 `event.sender` 和 `state.id` 定位玩家，忽略外部发送者。先隔离登录凭据，再按提及、已识别入口、普通消息判定。每条消息最多进入一条业务路径。下表中的聊天和管理操作以已登录为前提。

| 输入 | 结果 |
| --- | --- |
| `#login abc@ai123` | 按完整密码认证；已登录则只提示，不重复签发 |
| `@ai #login abc`、`#登录 abc@ai` | 拒绝把疑似凭据交给模型；只提示正确登录方式，不执行旧词 |
| `@ai #new 怎么用`、`#stop @ai` | 提及优先，只聊天，不执行新建或停止 |
| `＠AI AI 你好`、`你好 @Ai` | 移除首个提及，再剥离开头的整词 `AI`，提交 `你好`；结果为空只提示用法 |
| `AI 对话 list` | 提交正文 `对话 list`，不切换会话；这是需要公告的行为变化 |
| `#new 问题`、`#resume 0`、`#session clear` | 返回用法，无新会话、无模型调用、无变更事件 |
| `#broadcast world reset`、`#broadcast all on` | 拒绝未支持或缺失的范围，绝不回退成全局修改 |
| `#news`、`#stopwatch`、`AI你好`、`Assistant conv list`、`stop` | 普通消息，不调用模型；仍尝试恢复 JWT |

登录参数不得出现在应用日志、命令审计、异常或回显中。`services/agent/script_feedback.py` 与 `services/agent/progress/store.py` 的敏感词识别同时覆盖新旧登录词；识别敏感内容并不意味着旧命令可执行。实机取证不保存明文口令、JWT 或包含密码的截图。

## 授权与状态归属

访问条件按功能声明，本轮只需要公开登录、已认证、管理员三种。登录之外，命令和 `host.*` 保持共用 `ensure_authenticated`；管理员判断复用 `is_admin`。帮助和执行调用同一判断，执行不信任先前展示结果。后续替换判断逻辑即可接入 `mcai.model` 和 `mcai.broadcast`；本轮不创建假权限节点，不要求世界 UUID，不向模型暴露管理命令。

- 会话：使用显式 `player_name`，不用 `ConnectionState.player_name`。新连接 active 为空；`new`、`resume` 成功更新 active 并发一次 `session.changed`。保留 `host.session.request` 的 `clear`、`history`，列表与历史不发变更事件。
- 停止与模型：保留 `request_stop`，不换成 `cancel_player`，不递增 generation；已有请求按原 provider 运行，切换后新问题独立排队。钩子不等待模型或桥往返。
- 广播：沿用 `BroadcastPolicy` 的 `all`、`players` 和原子更新；名单匹配不区分大小写，保留展示名。`player … off` 不覆盖 `all on`；`reset` 关闭并清空。聊天与 DDUI 仍在提交时选策略，只广播成功问答。

## 迁移与回退

升级前备份旧配置，核对自定义别名、提及、被删除的入口和欢迎语。若过去靠删除入口限制能力，先评估重新开放的影响，再决定是否升级。删除两项旧字段，保留原管理员、密钥、工具总开关、黑名单和存储路径。旧字段残留时给出定位与迁移说明；不自动重写配置或加载旧树。`{help_command}` 展示 `#help`。

回退时恢复匹配的 Host、Addon 与配置并重启。保留会话、JWT、广播文件及已产生的历史记录；协议和存储格式均无需转换。实现阶段若发现必须改变上述授权或持久化契约，先返回方案评审。
