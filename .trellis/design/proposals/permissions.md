# 权限设计：默认只读，按需分配角色

**规划中，尚未实现。** 现行行为见[配置说明](../../../docs/configuration.md)和[游戏内命令](../../../docs/commands.md)。本文规定接入后的默认值、命令和文件格式。

## 只填管理员名单就能开服

服主在已有 `config.json` 的 `auth` 中设置 `admins`，其余登录配置保持不变：

```json
{
  "auth": {"admins": ["Riceawa"]}
}
```

Riceawa 能使用所有已启用功能。Steve 登录后能问 AI「我背包里有什么」「我看着的是什么方块」，也能管理自己的对话，但不能让 AI 放置方块。无需创建权限文件、指定默认角色或执行权限初始化命令。空名单不会自动把第一个登录的玩家设为管理员。

需要分工时，Riceawa 在聊天栏输入：

```text
#perms user Steve role builder
#perms user Alex role developer
#perms user Steve info
```

前两条分别让 Steve 使用游戏命令、让 Alex 开发和试玩脚本。角色分配全局生效；第三条显示 Steve 在当前世界的实际权限。要收回 Steve 的全局定制，使用 `#perms user Steve reset`。只有首次成功保存差异时，Host 才创建 `configs/permissions.json`。上面两次授权得到的完整文件就是：

```json
{
  "users": {
    "Steve": {"role": "builder"},
    "Alex": {"role": "developer"}
  }
}
```

## 四个预设

下表是没有自定义规则时的授权。✓ 表示角色允许，实际操作还要满足功能开关和资源条件。

| 能力 | player 普通玩家 | builder 建造者 | developer 开发者 | admin 管理员 |
| --- | :---: | :---: | :---: | :---: |
| 默认模型聊天、帮助、本人会话、任务计划、停止 | ✓ | ✓ | ✓ | ✓ |
| 查询玩家、方块、实体、背包，查 Wiki、只读 MCP | ✓ | ✓ | ✓ | ✓ |
| 查看和切换模型 `mcai.model` | — | ✓ | ✓ | ✓ |
| 执行游戏命令 `mcai.command` | — | ✓ | ✓ | ✓ |
| 共享工程读写、预检 `mcai.workspace` | — | — | ✓ | ✓ |
| 导出工程 `mcai.workspace.export` | — | — | ✓ | ✓ |
| 运行脚本、订阅、个人调度 `mcai.script` | — | — | ✓ | ✓ |
| 管理世界持久部署 `mcai.script.deploy` | — | — | — | ✓ |
| 管理当前世界广播 `mcai.broadcast` | — | — | — | ✓ |
| 查询、修改、重载权限 `mcai.permissions` | — | — | — | ✓ |

**只读指不能通过 AI 改动游戏世界和共享工程。** 仍可保存本人对话和任务进度。基础能力要求登录，不逐项建节点。`#login` 是唯一免登录命令。

- `auth.admins` 是 `admin` 的唯一来源，变更后重启 Host。权限文件和游戏命令都不能分配、继承、修改 `admin` 或设置 `mcai.permissions`。名单内玩家始终保有管理入口；已有普通用户规则在其担任管理员期间不生效，移出名单前应检查旧规则。
- `dev_mode` 让所有玩家自动登录并获得全部业务能力，只有同时在 `auth.admins` 中的玩家才能用 `#perms`。仅用于隔离测试世界。
- 管理员也受功能开关、`agent.command_denylist`、脚本准入、归属检查、文件版本和预算约束。`builder` 可以执行范围很广的命令，只给可信玩家。`developer` 可修改共享源码，其他人以后可能执行这些改动。个人目录不隔离权限；[动态 JS](../../../docs/dynamic-js.md) 有行为包能力，关闭命令助手或禁止持久部署不构成脚本沙箱。

## 按实际动作授权

以下省略 `mcai.`。同一行的多个节点须同时满足，子节点不自动授予父节点。

| 动作 | 所需节点 | 额外约束 |
| --- | --- | --- |
| `#models`、`#use` 及完整命令 | `model` | 无权限仍可用默认模型聊天 |
| `#broadcast` 下的 `status`、`on`、`off`、`player`、`reset` | `broadcast` | 只读写当前存档；广播仍默认关闭，提交时固定可见范围 |
| `run_command` 的 `server`、`addon` 通道 | `command` | 两者都查黑名单；不影响 Host 自身交付和协议消息 |
| 工作区文件、`workspace_status`、`run_workspace(check_only=true)` | `workspace` | 预检不发布；沿用各自工具开关。无脚本查询权不附带部署比对 |
| `export_workspace` 的 `runtime`、`dev` | `workspace` + `workspace.export` | 导出开关开启，校验快照和产物路径 |
| 内联执行、临时订阅与退订、本人调度、运行列表和诊断 | `script` | 个人实例只操作本人；世界列表仅返回允许公开的字段，诊断只回发布者原会话 |
| 工作区 `temporary`、`schedule` | `workspace` + `script` | 调度按本人归属；先规范化省略的生命周期参数 |
| 内联持久事件发布和替换、世界部署停用和删除 | `script` + `script.deploy` | 按世界和部署 ID；同名 `target="schedule"` 走个人调度规则 |
| 工作区 `persistent` 发布 | `workspace` + `script` + `script.deploy` | `run_workspace`、`put_js_deployment` 均启用；更新同样检查 |
| `ctx.cmd` → `host.command.request` | `script` + `command` | 每次检查 `dynamic_js.enabled`、`allow_commands` 与黑名单；持久工程不新增命令通道 |

已发布的世界工程可以由有部署管理权的人停用或删除，不要求能编辑源码。查看列表不等于能修改实例。权限管 Host 提供的操作，不承诺限制脚本通过游戏 API 可产生的一切效果。

## 管理命令

沿用[英文命令清单](../decisions/command-design.md)。`#perms` 的帮助、查询和写入均仅向管理员开放，结果私发给操作者，不作为模型工具。名字含空格时加双引号，目标无需在线。角色名和节点用小写英文标识。

| 命令 | 行为 |
| --- | --- |
| `#perms user Steve role builder` | 设置全局唯一角色，保留个人节点例外，不叠加旧角色 |
| `#perms user Steve reset` | 清除全局个人角色和例外，回到默认角色；保留世界记录 |
| `#perms user "Alex Wu" set mcai.model false` | 设置个人明确允许或拒绝，值只能是 `true` 或 `false` |
| `#perms user "Alex Wu" unset mcai.model` | 只删这一条，恢复继承 |
| `#perms world` | 查看当前存档 UUID |
| `#perms world user Steve set mcai.command false` | 在当前世界写入例外；`world user` 同样支持 `role`、`unset`、`reset` |
| `#perms user Steve info` | 显示全局和本世界的角色、个人例外及最终能力 |
| `#perms check Steve mcai.command` | 解释当前世界的节点结果、来源和实际限制 |
| `#perms role list`、`#perms role builder info`、`#perms tree` | 查看可用角色、继承与节点说明 |
| `#perms reload` | 只重载权限差异文件，不重载主配置或命令路由 |

**写入省略 `world` 就改全局，查权默认看当前世界。** 写入回执明确标出全局或世界 UUID、目标、旧值、新值、实际效果；有另一层覆盖时说明原因。世界身份未知时，世界写入直接拒绝，绝不改写全局；全局写入可用，回执不猜测本世界结果。拒绝对名单内管理员改权。自定义角色定义和批量修改用文件完成。

例如给 Steve 全局分配 `builder`，再在生存世界执行上表的 `world user` 命令。此时查权应得到类似结果：

```text
Steve · 生存存档 9d511343-731e-4934-9e81-3942702a3b68
mcai.command：拒绝
来源：本世界个人设置 false，覆盖全局 builder 的允许。
```

执行 `#perms world user Steve unset mcai.command` 后恢复允许。若此时服主禁用了 `run_command`，结果应显示「节点允许；run_command 不可用：工具已禁用」，不能误报 Steve 缺少角色。

## 只在需要时细化配置

主配置可以完全省略 `permissions`。默认值如下，路径相对 `config.json` 所在目录。`watch_files` 仅控制外部编辑自动加载，不影响游戏内操作和手动重载。

```json
{
  "permissions": {"file": "configs/permissions.json", "watch_files": true}
}
```

下面是一份独立的差异文件示例。普通玩家可以切换模型；负责广播的 `moderator` 继承这一点。Steve 在全局是不能切换模型的建造者，在生存世界还禁止执行命令。Alex Wu 只在这个世界负责广播。

```json
{
  "roles": {
    "player": {"permissions": {"mcai.model": true}},
    "moderator": {"extends": "player", "permissions": {"mcai.broadcast": true}}
  },
  "users": {
    "Steve": {"role": "builder", "permissions": {"mcai.model": false}}
  },
  "worlds": {
    "9d511343-731e-4934-9e81-3942702a3b68": {
      "users": {
        "Steve": {"permissions": {"mcai.command": false}},
        "Alex Wu": {"role": "moderator"}
      }
    }
  }
}
```

### 一次只看一个角色

1. 已认证的管理员与开发模式先按预设规则处理。其余玩家按「本世界指定角色 → 全局指定角色 → `player`」选一个角色。世界角色**替换**全局角色，离开该世界即恢复；个人节点例外独立保留。
2. 每个业务节点从上到下取第一个命中值：**本世界个人 → 本世界角色链 → 全局个人 → 全局角色链 → 内置预设 → 拒绝**。世界层只查该层显式写入的节点，不把全局角色值提前。角色链从本人角色到单一父角色逐级查找。三个内置业务预设各自独立，修改 `player` 不会改写 `builder`，显式继承 `player` 的角色会受影响。
3. 每个来源内部先查精确节点、再查 `mcai.*`。通配符只覆盖七个业务节点，不能取消基础聊天或赋予改权能力。个人 `mcai.*: false` 优先于同层角色的精确允许。`false` 终止查找，删除键才恢复继承。
4. 最后按具体动作核对组合节点、开关、世界身份和资源条件。查权显示命中路径和能确定的限制，不能提前保证将来的文件版本、命令内容或游戏执行一定成功。

顶层 `roles`、`users`、`worlds` 均可省略。新角色必须用 `extends` 指向一个已有非管理员角色，最终落到业务预设。内置预设只能改节点。世界中可写 `users`，也能用 `roles` 覆盖已有角色的 `permissions`，不在世界内定义继承。比如 `worlds.<UUID>.roles.builder.permissions` 里的 `mcai.command: false` 影响该世界所有建造者及其派生角色。

拒绝未知字段、未知节点、无效角色引用、循环继承、非布尔值、重复 JSON 键、归一化后重名和非 UUIDv4 世界键；错误指出文件、字段与冲突来源。玩家名沿用管理员匹配规则：去首尾空白、`casefold`，保留展示名。只在授权匹配中归一化，不改 JWT 或会话身份。

## 在线改权与存档隔离

- 以当前事件 `sender` / `player_name` 和 `connection_id` 为准。复用 `READY_V2` 后后台解析的可信世界 UUID，断线清绑定。无本地覆盖的已知世界用全局规则；身份未知且世界规则可能改变结果时暂拒该能力。基础聊天、本人会话与停止照常。工作区、进度、世界管理要求可信 UUID，广播未就绪时仅私聊。复制存档保留相同 UUID 会共用规则。
- 启动时文件不存在就用预设；存在但无效则在监听前失败。运行中外部保存或手动重载整份校验后切换。坏文件或已加载的文件丢失时保留上版并拒绝覆盖写入；恢复合法内容后可重载。想清空定制请保存 `{}`。首次创建、并发写入和外部编辑均需防止覆盖；落盘失败不能宣布成功。
- 撤权后，排队任务、下一次模型请求和未提交的操作按新权限检查。非默认模型失权后清除选择，旧请求明确拒绝，不偷偷切换。新授予的工具和工作区下一轮完整可用。已发生的修改和已发出的请求不谎报撤销，未发布草稿保留，未知回执不自动重试。
- 旧个人调度、世界部署不自动停用。改权回执提醒管理员核查实例；后续 `ctx.cmd` 每次重查。进度恢复按玩家、世界、对话和有效能力判断；后台诊断还要核实原发布者、连接与活动会话。权限变更不要求重新登录。

## 升级与回退

新旧服使用相同预设。保留 `auth.admins`、`agent.command_denylist`、功能开关和按世界保存的广播文件。**升级后普通玩家默认失去模型切换和游戏命令执行权。** 若只想恢复模型切换，在差异文件中只写 `mcai.model`；要恢复原先两项能力，可在升级前准备：

```json
{
  "roles": {
    "player": {"permissions": {"mcai.model": true, "mcai.command": true}}
  }
}
```

这会向所有 `player` 开放游戏命令，优先考虑只给可信玩家分配 `builder`。升级前备份主配置、已有差异文件、广播和进度数据。回退旧版会重新放开普通玩家的模型切换与已启用的命令工具，也无法表达世界拒绝；先限制访问、关闭有风险的工具，再恢复匹配版本与备份。保留新增进度和审计供核对，不用旧备份覆盖上线后的世界改动。
