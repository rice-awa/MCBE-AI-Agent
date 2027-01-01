# 动态 JS：在游戏里试做新玩法

[简体中文](dynamic-js.md) · [English](dynamic-js.en.md) · [返回首页](../README.md)

想放一次烟花，直接告诉 AI 在哪里放。想做一把每次挥动都能发射剑气的剑，建议先开启工作区。下次说“把剑气的范围缩小一半”，AI 就能读取原来的源码接着改。

## 在 config.json 中启用功能

**动态 JS 执行、工作区和工作区导出默认都关闭，开启后仍需相应权限。** 在服务端的 `config.json` 中手动将需要的开关设为 `true`，保存后重启服务。试玩双人乒乓球只需开启第一项。想保留源码就同时开启第二项，想试玩后打包分享就三项都开。

| 想做什么 | 需要开启的配置 | 依赖 |
| --- | --- | --- |
| 运行一次脚本、订阅事件或保存世界规则 | `agent.dynamic_js.enabled` | 首次自动安装检查器需要 Node.js 和 npm |
| 读写工作区里的项目文件 | `agent.workspace.enabled` | 要在游戏中运行工作区代码（`run_workspace`），还需开启动态 JS |
| 将工作区导出为 Addon 或源码工程 | `agent.workspace.export.enabled` | 必须同时开启工作区，否则服务无法启动 |

脚本拥有行为包权限，没有独立沙箱。先备份世界，并按[快速开始](../README.md#快速开始)安装同版本的服务和 Addon，开启 Beta API。当前行为包的 [manifest](../MCBE-AI-Agent-addon/behavior_packs/MCBE-AI-Agent/manifest.json) 已声明 `script_eval`。

**静态检查自动准备。** 启用需要检查的脚本工具后，`python cli.py serve` 会先验证本地检查器，缺失或损坏时按锁文件自动安装，优先使用 npm 缓存。之后复用本地副本；`python cli.py info` 只查看状态。安装失败时普通聊天仍可用，未通过检查的脚本不会下发。离线部署可从同平台准备机复制 `services/agent/preflight/node_modules`，或用已有缓存运行 `python services/agent/preflight/prepare.py --offline`。

### 本地开发：快速体验全部三项功能

仅在隔离的本地测试世界使用开发模式。`--dev` 会跳过登录，让**所有玩家**获得全部业务能力，但不会自动开启功能，也不会授予名单外玩家 `#perms` 权限。先在 `config.json` 的现有 `agent` 节点中修改这三个开关，保留其他设置：

```json
{
  "agent": {
    "dynamic_js": { "enabled": true },
    "workspace": {
      "enabled": true,
      "export": { "enabled": true }
    }
  }
}
```

保存后用 `python cli.py serve --dev` 启动服务。连接世界后即可直接试运行，无需配置管理员名单。

### 常规模式：只启用动态 JS

试玩乒乓球时，将你的游戏名（示例为 Alex）加入已有的 `auth.admins` 列表，只授权可信管理员。按下例修改对应字段，保留其他设置。示例关闭了命令助手 `ctx.cmd`，脚本仍可通过游戏 API 改变世界。

```json
{
  "auth": { "admins": ["Alex"] },
  "agent": {
    "dynamic_js": { "enabled": true, "allow_commands": false },
    "workspace": {
      "enabled": false,
      "export": { "enabled": false }
    }
  }
}
```

保存后用 `python cli.py serve` 启动服务，连接世界并登录。

## 授权与撤权

管理员可用 `#perms user Alex role developer` 让可信玩家开发和试玩脚本。工程由同世界玩家共享，`players/Alex/` 只是目录，不能阻止其他有权玩家修改源码。运行或发布他人修改的工程前，请先检查改动。

- 编辑和预检需要 `mcai.workspace`。导出还需 `mcai.workspace.export`；运行还需 `mcai.script`。`check_only=true` 只预检，不发布代码。
- `mcai.script` 允许临时脚本、订阅和本人调度。`ctx.cmd` 还要 `mcai.command`、`allow_commands` 和命令黑名单检查。关闭助手不能隔离游戏 API。
- 发布、替换、停用或删除世界部署还需 `mcai.script.deploy`，`developer` 默认没有。工作区持久发布还需启用 `run_workspace` 和 `put_js_deployment`。同名个人调度必须明确指定 `target="schedule"`。

撤权不会停止已有实例。请管理员让 AI 列出本世界部署，按 ID 核对并停用不再需要的版本。个人调度由本人管理，必要时先临时恢复本人权限，停用后再收回。未收到回执的操作先到现场核实，不要直接重复执行。

## 试运行动态 JS

先试只读请求：`@ai 用动态 JS 读取我的坐标和维度，只运行一次，不修改世界。` 对照游戏中的位置，确认返回了实际结果。

## 乒乓球调试

按[双人乒乓球示例](../README.md#进阶玩法)搭好球台后，在原对话里继续说就行。

- **只搭了球台**：`@ai 让我们左右走就能接球`。两个人轮流移动，看看各自的球拍是否跟着走。
- **球不动了**：`@ai 看看球为什么不动了`。让 AI 先检查原来的游戏是否还在运行，避免同时发出两个球。
- **中途停赛**：`@ai 停一下乒乓球`。确认不再发球、比分不再变化。`#stop` 只取消当前请求，不会停掉已经运行的游戏。

停赛后球台会留在原地。想恢复场地，最稳妥的办法是回到试玩前的世界副本。

## 把多个玩法放进一个 Addon

从一开始就开启动态 JS、工作区和导出，搭好球台后可以接着说：

> @ai 保留乒乓球，再加一个像素画板。
>
> @ai 只把球速调慢一点。
>
> @ai 导出整个 Addon。

可反复使用的玩法优先写进同一工程。主入口（默认 `src/main.ts`）加载乒乓球和画板；调整球速只需改乒乓球的代码。**重新运行主入口会一起初始化两个玩法**，正在进行的对局可能重置。只想保存修改时，可以说“先别运行”。

## 哪些规则会留下来？

| 用途 | 工具 | 生命周期 |
| --- | --- | --- |
| 立刻运行一次 | `execute_js` | 未指定 ID 的临时任务在本轮结束时清理；已改动的世界不会自动还原 |
| 新增可反复使用的玩法 | `run_workspace(entry="players/Alex/pong.ts", lifecycle="persistent", deployment_id="alex-pong")` | 保存编译产物，世界就绪后恢复监听和周期任务。省略 `entry` 可运行整包 |
| 临时试玩 | `run_workspace(entry="players/Alex/pong.ts", lifecycle="schedule", deployment_id="alex-pong")` | 跨轮运行，重载后不恢复。`#stop` 和 Host 断线不会停止调度 |
| 本轮临时监听 | `subscribe_js`、`unsubscribe_js` | 仅用于本轮内能触发并核实的事件 |
| 维护内联世界事件 | `put_js_deployment` | 沿用原 ID，停用保留记录，删除移除记录 |

**修改玩法时沿用原入口、作用域和 ID。** 独立玩法并入整包前，先确认主入口的引用，停用原来的独立实例并核对结果，避免同一动作触发两次。直接调用 `run_workspace` 省略生命周期时，带 ID 是个人调度，不带 ID 仅本轮有效。

`list_js_runtime()` 同时查世界部署与本人调度，已知目标可传 `target="world"` 或 `target="schedule"`。只启用其中一类时用对应的 `list_js_deployments` 或 `list_js_subscriptions`。个人调度看 `schedules`，只登记监听器时看 `instances` 的 `waiting_event` 和监听数。用实际触发验证效果。

同步更新 Host 和 Addon 后，新发布的持久工程会记录入口和编译版本。`workspace_status(entry="players/Alex/pong.ts")` 可用当前草稿核对同入口的部署，`source_changed` 为 `true` 表示编译产物不同，`false` 表示相同，`null` 表示未知。仅修改注释可能不改变产物。

世界事件和持久工程共用空间。用 `list_js_runtime(target="world")` 查看部署占用 `deployment_storage_bytes`、上限 `storage_limit_bytes` 和剩余 `storage_remaining_bytes`。每条记录的 `storage_bytes` 是该项大小，顶层同名字段却是引擎统计的全部动态属性占用，不能拿它推算余量。

`STORAGE_BUDGET_EXCEEDED` 表示世界部署空间不足。回执中的 `storage_required_bytes` 是替换后整份数据所需的字节数（发布时含停用预留），`storage_shortfall_bytes` 是缺口。源码已保存不代表玩法已启动：`not_started` 表示未执行；入口已执行后才保存失败，可能已改动世界，请先核查现场。`SIZE_EXCEEDED` 才表示单个产物过大。

世界部署列表用 `kind` 区分 `event`（事件部署）与 `workspace`（工作区工程），记录版本、运行实例、监听数、活动任务和最近成功刻。替换或重载后计数重新开始，缺失不代表零。回调即使只过滤掉其他玩家也可能计为成功。
重新进入世界后检查状态并重新测试。保存规则不等于保存分数，跨重启续玩需要另行设计进度存储。工作区工程使用 `@minecraft/agent` 调度，没有动态 JS 的命令通道。

个人订阅只响应本人的拾取和丢弃。其他玩家、非玩家实体或来源不明的事件只增加 `filtered`，不会运行个人回调。世界部署若只针对某位玩家，需要在脚本中自行过滤。

`size` 和 `schedule_size` 分别是本人订阅和调度的总数。看到 `truncated=true` 时，即使返回的列表为空，也不能据此判断任务已停止或重新发布。知道订阅的 key 就能直接取消，不必先列出全部订阅。

个人调度和世界部署可以同名。比如两者都叫 `ball`，要停自己的调度就说「停掉我的 `ball` 调度」。AI 停用或删除时必须指定 `target="schedule"`（本人调度）或 `target="world"`（世界规则和持久工程）。

世界部署 ID 只能用 1–128 个 ASCII 字母、数字、下划线或连字符，如 `fireworks-1`。个人调度可用中文，`deployment_id` 只去掉首尾空白，保留内部空格。要创建本轮临时任务，请省略这个参数；只传空白会被拒绝。

关闭服务端功能前，先让 AI 停用或删除已有的世界部署并确认结果。单独关闭服务端开关不会清除世界中保存的代码，也不会撤销已经发生的变化。

## 把工作区交给别人

开启导出后，说“导出整个 Addon”即可拿到一个包含主入口所加载玩法的 `.mcaddon`（`runtime`）。要继续开发就说“导出源码工程”（`dev`）。未接入主入口的草稿和只在世界中运行的内联脚本不会自动成为包里的玩法。

`export_workspace` 只需开启工作区和导出。想单独试玩或分享贪吃蛇，可给 `run_workspace` 或 `export_workspace` 传 `entry="players/A/snake.ts"`，无需改主入口。省略 `entry` 时仍以配置的主入口为准。

本轮修改先存为草稿。正常结束、实际运行或导出前，系统会自动核对并成组发布；`check_only=true` 只预检，不发布。若其他人已改动同一文件，`FILE_CHANGED` 会指出冲突路径，需重新读取并合并。发布源码不等于运行成功，运行失败也不会回滚已发布的文件。

`runtime` 导出后，打开 `mcaddon_path` 指向的 `payload/<包名>.mcaddon` 即可导入双包。手动部署时使用同目录下的 `behavior_packs/` 和 `resource_packs/` 即可。文件数、总字节数和 `max_export_bytes` 限额都包含归档和解包文件。

每次导出都从选定入口的源码快照重新构建，不会在世界中启动玩法。运行后如果改过文件，导出的是改动后的版本。旧 `build/` 目录不会被读取或清理。

- 同目录有 `helper.js` 和 `helper.ts` 时，`import { x } from "./helper.js"` 使用 JS，省略扩展名则优先 TS。删除 JS 后，原来的 `./helper.js` 引用也能找到 TS。需要指定 TS 时可直接写 `./helper.ts`。
- 只负责初始化的模块请写成 `import "./init"`。三个目标都忽略包里的 `sideEffects` 和源码的纯函数标注，避免导出时漏掉初始化。
- `runtime` 按实际引用打包本地 JS 和 JSON，不支持第三方包。导出支持 JSON 不会放宽 `run_workspace` 的准入限制。
- `dev` 是当前入口的工程，包含所需的运行文件、数据和类型声明，不是整个世界的备份。缺少 esbuild 时只能导出未经编译验证的源码。若警告提示无法裁剪依赖，分享前先检查是否包含其他工程文件。在独立目录按随包 README 安装依赖并构建。

如果导出成功但提示快照清理失败，直接使用返回路径下的产物即可，无需重新导出。

## 技术细节与排错

[Agent](../services/agent/tools/dynamic_js.py) → [Gateway](../services/gateway/dynamic_code.py) → [Addon](../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/)

### 计数循环在哪里能用？

[同步升级 Host 和 Addon](build-addon.md#排查脚本规则不一致)。`for(let i=0;i<8;i++){...}` 的起止值必须是十进制安全整数字面量；`<`、`<=` 配 `++` 或 `+= 1`，`>`、`>=` 配 `--` 或 `-= 1`，最后一次更新也不能越界。循环体必须加花括号，不得改写任一层计数器。顺序相加、嵌套逐层计入：13 × 13 访问 169 个点，计 13 + 169 = 182 次；16 × 16 计 272，超过 256 会拒绝。大规模作业用 `ctx.batch`。

**单拍预算只适用于内联 JS。** 在 `execute_js` 脚本或 `subscribe_js`、`put_js_deployment` 的事件处理器正文顶层直接注册 `ctx.every` 或 `ctx.after` 时，入口和每个受管回调分别有 256 次静态展开预算。可以读取 `ctx.ownerName` 和 `ctx.request_id`。用正整数 tick 字面量和无参箭头函数块；`every` 的键用字符串字面量：

```js
ctx.every("dance", 2, () => {
  for (let i = 24; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1)), saved = tiles[i];
    tiles[i] = tiles[j];
    tiles[j] = saved;
  }
});
```

这里 `tiles` 是已准备好的 25 个元素。每 2 tick 最多洗牌一次，上一次未完成不会重入；一次性延迟用 `ctx.after(2, () => { ... })`。周期任务没有终身次数上限，结束时用 `ctx.stop("dance")`。每个执行实例最多 16 个资源位（含根监听），受管调度和跟踪的原生资源全局合计最多 64 个。静态预算不是 CPU 限时。不要把计数循环放在 `for...of`、任意高阶函数或嵌套注册的回调中，也不要给 `ctx` 起别名或改写其方法。

**工作区仍可使用调度，但回调内的计数循环不享受上述例外。** `run_workspace` 检查的是 esbuild 编译产物。源码顶层的注册会被包进立即执行函数（IIFE），`@minecraft/agent` 的 `ctx` 通过 `__ctx` 绑定。此时直接在回调里写计数循环会在下发前被拒绝。遍历已有集合时可用 `for...of`。

### 怎样读脚本诊断？

- 循环错误中的 `行:列` 指向出错的 `for`。`remote_receipt=true` 表示收到远端回执；`not_started` 和 `side_effects=none` 只说明这次代码未执行。若结果未知或已经开始执行，先核对实际状态，不直接重放。
- `TS2339` 若提示 `string | Block`，检查是否用 `[block, type]` 存储了两种不同类型。JS 可改用 `tiles.push({block, type})`，再用 `for (const {block, type} of tiles) { block.setType(type); }`。工作区 TS 可显式声明 `const tiles: [Block, string][] = [];`（从 `@minecraft/server` 导入 `Block` 类型）。真正的字符串不能调用 `setType`。

### 执行、部署和故障排查

- 宿主检查开关、动作权限和代码规则，经 MCBEWS/2 发送到 Addon。一次执行可以读取当前玩家和维度；订阅使用事件对象 `__ev`，接受 `world.beforeEvents.*`、`world.afterEvents.*` 或 `system.afterEvents.*`（不支持 `system.beforeEvents.*`）。`beforeEvents` 可同步设置 `__ev.cancel = true` 取消事件，改世界需经 `system.run` 延后到可写阶段。个人订阅按触发玩家过滤，世界部署需要自行限定影响范围。
- `world.beforeEvents.itemUse` 从 `__ev.source` 取玩家；临时订阅和持久事件回调不注入 `@minecraft/server-ui`。订阅默认上限 32 个，满额时拒绝新键，同键仍可替换。
- 默认单段代码上限 16 KiB。入口默认限时 3 秒，网关最多等 15 秒接收桥接回执。同步代码阻塞时无法保证强制停止。
- **升级前先备份世界，分片版仅在副本试验，未实机验证。** 单属性版预算为 24 KiB；分片版逻辑预算为 256 KiB（262,144 字节），每片最多 24 KiB。实际以上限回执为准。按序列化后的 UTF-8 计量，替换只算新版本，发布时为每条启用记录预留停用和时间戳增长空间。停用仍保留记录。
- 读取旧世界不会迁移。首次成功写入时切换为分片索引；写入期间新旧快照可能共同占用约 512 KiB，另有索引和键名开销。`STORAGE_STATE_UNKNOWN` 时停止写入，重载后核对。旧版无法读取索引；回退前先停写并另存当前世界，再恢复迁移前备份及配套版本，备份后的进度不会自动合并。
- **旧存档报空间不足时，停用失败的部署仍在运行。** 先确认哪些部署不再需要，删除它们释放空间，再重试停用。系统不会自动删除部署，也不会覆盖损坏或版本未知的记录。详见[配置参考](configuration.md)和[部署实现](../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts)。
- `run_workspace` 回执分开返回 `persistent`（本次保存已确认）、`restore_on_reload`（是否安排恢复）、版本、运行实例、监听数、活动任务和最近成功刻。未知状态返回 `"unknown"`，先用 `list_js_runtime(target="world")` 核对原部署 ID、版本与发布执行 ID，不要盲目重放。恢复出的实例发生异常时沿用原发布账本、版本与执行关联进入故障诊断。
- `python cli.py info` 显示配置启用的工具。普通玩家的模型看不到动态 JS 工具；本轮没有可读指南时，模型也看不到 `read_skill`。工具不可用时，核对功能开关、版本、Beta API 和 `#perms user Alex info`。自定义工具白名单须包含所需工具，但不能替代功能开关。
- 超时可能发生在写入之后，先检查世界和 `data/dynamic_js_audit.jsonl`，再决定是否重试。
- **脚本报错会主动找你。** 同轮后续请求仍会先拿到故障；如果活动实例的异常发生在最后一次模型请求之后、或回复已经结束时，服务会为发布者补一次诊断（不要求你再发消息），说明位置、已停止的任务和排查方向。诊断不调用工具，不修改世界，也不写入对话历史；关闭 `agent.dynamic_js.fault_feedback.enabled` 后，仍可在原对话的后续请求中读取故障。故障只回原对话和发布者本人：新连接不会自动选旧对话。同一 Host 进程内，显式恢复原对话后，会先核实世界身份再补查；切换对话或撤权后不投递。模型消费和私聊提交分别记录，提交并不表示客户端已读。
- **退订后**，若引擎解绑失败，只有原发布者在原对话中能读到旧实例的清理错误和尝试次数。通知丢失时，Host 在恢复对话或开始新一轮时按原执行 ID 最多补查两次，不会因此触发新版诊断。
- [动态脚本编写约束](../skills/dynamic-js/SKILL.md) · [技术设计与早期验证记录](../.trellis/archive/designs/mcbe-dynamic-js-eval.md)
