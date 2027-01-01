# 游戏内命令

[连接游戏](../README.md#快速开始) · [服主升级指南](configuration.md#迁移游戏内命令) · [管理动态脚本](dynamic-js.md)

在聊天栏输入 `#login <密码>`，再用 `#help` 查看自己可用的命令。只想看某组用法时输入 `#help session` 或 `#help model`，组名不带 `#`。只有登录命令可以在未登录时使用。

## 聊天与停止

- 用 `AI 你好` 提问，注意大写和空格。也可以在任意位置提及 `@ai`，例如 `你好 ＠AI`。提及不区分大小写，支持全角 `＠`。
- 提及优先于控制命令。`@ai #new 怎么用` 只会提问，不会新建对话；`#stop @ai` 也不会停止请求。系统去掉首个提及，再去掉开头独立的 `AI`，剩余内容为空时只提示用法。
- 登录是例外。密码中的 `@ai` 仍是密码的一部分。不要在登录命令前加提及，也不要用旧登录词；系统会拦截这类误用，不把口令交给模型。
- 单独发送 `#stop` 可取消自己正在运行和排队的请求，保留当前对话和历史，不停止跨轮调度或持久部署。

普通聊天（如 `AI你好`、`stop`、`#news`）不会发给模型。已识别的命令如果参数有误，例如 `#new 问题`、`#resume 0`，只会提示用法。

## 五个常用简写

| 简写 | 完整命令 | 效果 |
| --- | --- | --- |
| `#new` | `#session new` | 新建并进入空对话，保留已有历史 |
| `#list` | `#session list` | 列出本人的对话编号，标明当前对话 |
| `#resume 2` | `#session resume 2` | 切回编号 2；只接受本人已有的正整数编号，失败时保持原对话 |
| `#models` | `#model list` | 列出模型实例和当前选择 |
| `#use main` | `#model use main` | 按实例原名切换，只影响自己。选择名为 `list` 的实例用 `#use list` |

每位玩家单独登录。登录令牌（JWT）绑定玩家名，保存在 `storage.tokens_file`。重连后第一条消息会尝试恢复有效登录并续期，在线期间临近过期时也会自动续期。已登录时重复登录不会重新签发令牌。

重连后没有选中的对话。用 `#list` 查编号，看到 `#2` 时输入 `#resume 2`，编号前不加 `#`。每位玩家从编号 1 独立计数。

**新建或切换对话会取消自己正在运行和排队的请求。** 如果还需要当前回答，请等它完成后再切换。已保存的历史仍可恢复。

查看和切换实例都需要 `mcai.model`，默认由建造者、开发者和管理员使用。正常切换后，已经受理的请求仍由原实例处理。若权限被撤回，排队中的非默认请求会明确报错，不会转交其他模型；新问题使用默认实例。

## 管理员广播

管理员在游戏里输入 `#broadcast on`，即可让**当前世界**的所有玩家在聊天栏看到问答。聊天栏和面板提交的问题都会公开。例如：

```text
Alex 问 AI：帮我建一座小木屋
AI → Alex：我先找块空地。
AI → Alex：建好了，门朝着河边。
```

问题受理后立即显示，AI 的中间回复和最终回复随生成进度显示，提问者不会再收到一份私人副本。工具提示、思考、系统提醒和错误详情只发给本人。停止或失败不会撤回已显示的内容。

| 管理员命令 | 对当前世界的影响 |
| --- | --- |
| `#broadcast status` | 查看全员开关和提问者名单 |
| `#broadcast on` | 公开所有玩家的问答，即使玩家不在名单内 |
| `#broadcast off` | 关闭全员广播，名单内玩家的问答仍然公开 |
| `#broadcast player "Alex Wu" on` | 加入名单；改为 `off` 移出。名字含空格时必须加双引号，匹配不区分大小写 |
| `#broadcast reset` | 关闭广播并清空名单 |

每个世界默认关闭，重连和重启后保留设置。已受理的请求沿用提交时的可见范围；切换后可见范围不同的新消息会单独排队。世界身份尚未就绪时，AI 仅回复本人，管理员可稍后重试命令。

广播管理需要 `mcai.broadcast`。即便全局授予此能力，命令也只修改本世界的广播策略。

## 管理玩家权限

只有 `auth.admins` 名单内的管理员能用 `#perms`，开发模式也一样。回执私发。玩家可以离线，名字含空格时加双引号。不写 `world` 就修改全局，查询则显示当前存档的实际结果。

| 在聊天栏输入 | 效果 |
| --- | --- |
| `#perms user Steve role builder` | 让 Steve 可以切换模型和执行游戏命令，保留个人例外 |
| `#perms user "Alex Wu" set mcai.model true` | 单独放行选模；改成 `false` 即明确拒绝 |
| `#perms world` | 查看当前存档 UUID |
| `#perms world user Steve set mcai.command false` | 仅在本存档禁止 Steve 执行命令 |
| `#perms check Steve mcai.command` | 解释授权来源和已知限制 |
| `#perms user Steve info` | 查看全局、本世界的设置和实际能力 |
| `#perms world user Steve unset mcai.command` | 删除本世界这一条例外，恢复继承 |
| `#perms world user Steve reset` | 清除 Steve 在本存档的角色与例外 |
| `#perms user Steve reset` | 清除 Steve 的全局角色与例外，保留世界记录 |
| `#perms role list`、`#perms role developer info` | 查看角色和继承关系 |
| `#perms tree`、`#perms reload` | 查看节点说明，或重新加载差异文件 |

`role`、`set`、`unset`、`reset` 都支持 `world user` 和 `user`。首次成功修改才创建差异文件，不需要重新登录。授予 `developer` 前请先了解[脚本和共享工程的风险](dynamic-js.md#授权与撤权)。需要自定义角色或恢复升级前的权限，见[配置示例](configuration.md#恢复原有能力)。

## 从旧命令切换

**`AI 对话 list` 现在会把「对话 list」发给模型。** `AI conv list` 同理。所有以独立的 `AI` 开头的旧会话写法都应改成上表中的命令。文字命令不再支持 `clear`，请用 `#new`；游戏面板的清空与历史功能不变。

旧别名和自定义入口已失效。`#登录` 改用 `#login`，`帮助` 改用 `#help`，`#停止` 改用 `#stop`，`切换模型 main` 改用 `#use main`，`#广播 全服 on` 和 `#broadcast global all on` 改用 `#broadcast on`。`Assistant conv list` 不再触发任何操作。
