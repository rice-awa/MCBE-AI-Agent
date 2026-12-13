# 会话 26 / 35：现场证据、历史代码及离线对照

2026-12-13，时间 UTC+8。调查基线 `b6c1245`。现场依据为本地 conversations_v2 的两个会话及 `audit.sqlite3.requests`、动态 JS 回执；不收录整份对话、工作区、日志或身份凭据。`Tn/Mm` 是去掉 meta 后从 1 起数的轮次 / 该轮 `messages` 从 0 起数的索引。两者审计 provider=main，model=deepseek-v4-flash，轮次 status=ok 描述聊天成功，不是玩法健康。两次会话之间合入过 `d96291c`、`d742ae9` 等修复；不能把两条会话当成只改了一行的 A/B 实验。下方单变量对照使用相同仓库基线。

## 现场时间线

|会话 / 消息|时间|观察|
|---|---|---|
|26 `c-f07a1abd` T5/M28、32、36|09:04:18、31、42|前两次持久写结果未知；后一次 `pong-main` v1 ready。早期脚本没过滤桥接事件，M40 一次看到两块荧石，不据此推算循环数。|
|26 T6/M2 → T7/M2 → T8/M4 → T9/M2|09:05:23 → 09:06:09 → 09:08:14 → 09:19:42|v2 playerSpawn；v3–v5 itemUse；v4 分开球和球拍的绘制层；v5 削弱电脑。后续玩法反馈是可玩证据，未证明每版均成功恢复。|
|35 `c-33b5e75f` T3/M24、44|14:39:30、58|`pong-fantong` 第 1、2 次下发 8,338 / 8,738 B。先 itemUse，后再加方块交互；在事件内启动 `ctx.every`。M26 持久部署为空，M28 订阅和调度为空。|
|35 T4/M2、4、18|14:42，重发 14:42:51|玩家说“报错了”。tick 8014、8154 中心均为荧石；后一次红绿各 3。第 3 版 10,299 B 加原生 fallback 和二次取玩家的错误处理。|
|35 T5/M2、4、6、16|14:44，重发 14:45:09|玩家说“循环失效了”。tick 10427 仍在中心，查询没有调度。现场测得 `getPlayer` 为 undefined，`getAllPlayers`、`getPlayers` 为 function。第 4 版 10,548 B 修查询和报错，仍保留 fallback。|
|35 T5/M18、20|14:45:13–16|独立的 `probe-sched/probe-move` 在顶层注册。11519 注册，最后记成功 11533，stopped、completed=7，11571 测试位置已清理。第八次在回调内主动 stop，完成计数不再递增。没有第四版在现场重新触发后球移动的读数。|

35 的版本号是按下发顺序编的调查标签，并非回执给出的版本号。四次 `run_workspace` 均返回 `status=executed, execution_phase=completed, effect_verified=false`，没有 schedules。模型另起一次 `execute_js` 查询 `ctx.status('pong-run')` 得 null；新执行的 ctx 看不到其他实例，不能据此单独判断故障。用户补充的栈片段 `Error: cancelled at start (main.js:3143)` 对应当时构建 `Scheduler.start`；原始脚本错误栈并未随 JSONL 工具结果到达模型。

## 关键 JS 原句（不格式化，玩家名除外）

26 T8/M3，持久事件 v4（以下按行选摘）。

```js
const p=__ev&&__ev.source?__ev.source:null;
const it=__ev&&__ev.itemStack?__ev.itemStack:null;
if(!p||!it)return;
if(p.name.toLowerCase()!=="<PLAYER>")return;
if(it.typeId!=="minecraft:diamond")return;
const prev=world.getDynamicProperty("pong_handle");
const pl=world.getAllPlayers().find(q=>q.name.toLowerCase()==="<PLAYER>");
if(!pl)return;const d=pl.dimension;
const h=system.runInterval(step,6);
world.setDynamicProperty("pong_handle",h);
```

35 第 2 版，src/pong.ts。

```ts
function owner(): Player | undefined {
  return state.owner ? world.getPlayer(state.owner) : undefined;
}
```

35 第 3 版，src/pong.ts。

```ts
function startLoop(): string {
  try {
    ctx.every(LOOP_KEY, TICK, stepGuarded);
    return "ctx.every";
  } catch (err) {
    const text = err instanceof Error ? err.message : String(err);
    try {
      intervalHandle = system.runInterval(stepGuarded, TICK);
      return "runInterval (ctx.every 失败: " + text + ")";
    } catch (err2) {
      reportError("启动", err2);
      return "FAILED: " + text;
    }
  }
}
```

35 第 3 版，src/pong.ts。

```ts
function reportError(where: string, err: unknown): void {
  const text = err instanceof Error ? err.message : String(err);
  lastError = where + ": " + text;
  const player = owner();
  if (player) {
    player.sendMessage("§c[乒乓球] " + where + " 出错: " + text);
  }
}

function stepGuarded(): void {
  try {
    step();
  } catch (err) {
    reportError("循环", err);
    stopGame("§c游戏中断", "§f脚本出错");
  }
}
```

35 第 4 版，src/pong.ts。

```ts
function owner(): Player | undefined {
  if (!state.owner) {
    return undefined;
  }
  const name = state.owner;
  for (const each of world.getAllPlayers()) {
    if (each.name === name) {
      return each;
    }
  }
  return undefined;
}
```

## 15 项离线实验：回放的是故障基线

还原：按消息顺序对临时文件应用 `write_file` 和 `edit_file` 的每一项替换（旧内容唯一命中），遇实际 `run_workspace` 固化一次快照。用 `WorkspaceRuntime.compile_execution_target` 和 esbuild 0.27.7 打包，四版长度分别与回执一致；长度不能证明逐字节相等。成功会话取 T8/M3 部署体。临时实验用 Vitest 4.1.10、`handleEvalExecute`、`deployWorldScript`、仓库方块/玩家 mock 和独立 signal 集合；模拟 `itemUse` 事件源持钻石，逐 tick 推进假时钟，捕获每个回调各自的异常以模拟同 tick 多回调。没有加载真实游戏引擎。复现不依赖真实服务器或 LLM。

|编号|操作|故障基线结果|
|---|---|---|
|01–02|分别加载 35 第 1、2 版，触发，推进 20 tick|各 1 次 cancelled；零计时器，球 (2,-61,2)。|
|03|第 3 版同操作|1 个原生循环，5 次 TypeError，栈 owner → reportError → stepGuarded。|
|04|第 4 版同操作|原生 fallback，球 (0,-61,4)，受管数 0，stopDeployment 返回 false。|
|05|第 3 版开局后更新第 4 版并清本轮，再次触发|未重新触发前 20 tick 旧版仍抛 5 次；重触发后 3 个计时器，20 tick 抛 10 次。|
|06|原顶层 probe|stopped、completed=7。|
|07|26 v4 原 JS|第 6、18 tick 球从 (-8,-59,-3) 到 (-7,-59,-2)。|
|08|同一 `ctx.every('ping',4,...)` 分别从 execute 的原生事件和世界事件进入|前者 cancelled，后者 20 tick 更新计数 5 次。|
|09|世界事件成功返回、子 every 主动抛错|子循环消失，但列表 runtime_status=ready，successes=1，failures=0，玩家调度列表为空。|
|10|顶层 every 抛错|可查 status=failed、completed=0、error='Error: early failure'。|
|11|按 1→2→触发→3→触发→4→触发的固定顺序|4 个 itemUse、3 个方块监听、3 个原生计时器、受管为零；这是模拟序列，不是现场计数。|
|12–13|只在第 2 / 4 版顶层加一次 200 tick 的空 after 保持 owner，清轮次后再触发|第 2 版受管首拍 TypeError，completed=0；第 4 版 5 次成功，不走 fallback。空 after 只用于区分原因。|
|14|第 2 版只改玩家查询|依然 cancelled，球未动。|
|15|26 v4 仅把启动改成 `ctx.every('pong-run',6,step)`|首两次采样与 07 相同，删除后零计时器。仅验证开局及删除，不推广到整局。|

结论：事件等待期的资源归属、首拍使用的 API 和异常反馈是三个可独立失败的环节。前两版不会进入首拍；第三、四版捕获了注册错误，外部仍可能从残留前版听到 cancelled。不是单一循环先抛 cancelled 再继续运行。已有 [26/27 调查](../../12-13-dynamic-js-reliability/research/sessions-26-27.md) 的超时、桥接过滤与列表编码问题不作为本次故障的推断前提。
