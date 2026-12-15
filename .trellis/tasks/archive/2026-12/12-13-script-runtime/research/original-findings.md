# 2026-12-13｜两次乒乓球会话根因调查原文

下文保留上一轮诊断的结论、代码、执行链、实验表和架构判断原文（第 1–6 节及最终判断）。玩家名替换为 `<PLAYER>`，本机临时路径和引用标记改为仓库证据索引；第 7–9 节的修复提案与验收归入 [PRD](../prd.md)、[设计](../design.md) 和 [批次](../implement.md)。[现场与回放](session-evidence.md) 给出逐次证据和适用范围；[类型实验](typecheck.md) 是本次规划时的追加调查。

---

# 根因分析：问题确实出在现在的抽象层，但不是 `ctx.every` 本身

我对比了两条会话的原始 JSONL、模型生成的 JS 和 TypeScript、工具调用回执、SQLite 审计记录，以及 Addon 的实际执行代码。

另外，我从 `c-33b5e75f` 的历史工具调用中**还原了四个版本的工作区源码**，使用项目自己的编译器重新编译，四次产物大小与当时下发的记录完全一致。随后使用仓库真实的 Addon 执行器、调度器和模拟游戏环境做了 15 项离线回放。

结论比另一个代理给出的更深一层：

> **项目存在部署生命周期缺陷、SAPI 类型检查缺失、异步错误反馈断链三个独立问题。模型写出的错误代码又放大了这些问题。**
>
> 即使模型第一次就写对了 `world.getAllPlayers()`，按照现在工作区的运行方式，游戏仍然启动不了。我已经通过对照实验验证了这一点。

## 一、为什么同一个模型，一个成功一个失败？

两条会话使用的都是 `deepseek-v4-flash`，不是模型切换造成的。

| 对比项 | c-f07a1abd（成功） | c-33b5e75f（失败） |
|---|---|---|
| 会话编号 | 26 | 35 |
| 时间 | 12 月 13 日上午 | 12 月 13 日下午 |
| 模型 | deepseek-v4-flash | deepseek-v4-flash |
| 编程方式 | 单段 JavaScript | 多文件 TypeScript |
| 执行入口 | `put_js_deployment` | `run_workspace` |
| 事件注册 | 框架管理 | 模型直接调用 SAPI |
| 循环 | `system.runInterval` | `ctx.every`，后来回退原生 |
| 玩家查询 | `world.getAllPlayers().find()` | `world.getPlayer()` |
| 生命周期 | 持久事件部署 | 一次执行产生的上下文 |
| 实际效果 | 玩家能够游玩并要求调整难度 | 球停在中心、持续报错 |

**最关键的区别是执行入口与生命周期，而不是 JavaScript 和 TypeScript 的区别。**

### 1. 成功会话：模型写了什么？

`c-f07a1abd` 最终的钻石触发版本，实际代码是这样的：

```js
const p = __ev && __ev.source ? __ev.source : null;
const it = __ev && __ev.itemStack ? __ev.itemStack : null;

if (!p || !it) return;
if (p.name.toLowerCase() !== "<PLAYER>") return;
if (it.typeId !== "minecraft:diamond") return;
```

然后取得玩家：

```js
const pl = world.getAllPlayers().find(
  q => q.name.toLowerCase() === "<PLAYER>"
);
```

最后启动循环：

```js
const h = system.runInterval(step, 6);
world.setDynamicProperty("pong_handle", h);
```

这个模型写得并不复杂。它直接使用原生 SAPI，状态通过闭包维护，事件由 `put_js_deployment` 注册。

它的执行链是：

```text
注册持久事件部署
    ↓
等待玩家使用钻石
    ↓
执行游戏初始化代码
    ↓
启动循环
    ↓
持续更新球、球拍和比分
```

玩家后续反馈：

- 太快了。
- 球会覆盖球拍。
- 电脑太强了。

这些反馈比单纯的 `ready` 回执更有价值，证明玩法确实进入了运行阶段。

不过，成功会话也有缺陷。早期版本没有正确过滤 `scriptEventReceive`，可能重复启动循环，曾经扫描到两颗荧石球。不能因为它玩得起来，就把这套原生写法当成理想架构。

### 2. 失败会话：模型其实写得更工程化

`c-33b5e75f` 的模型拆分了三个文件：

```text
src/
├── main.ts      事件注册
├── court.ts     场地与方块操作
└── pong.ts      状态、碰撞、计分和循环
```

从代码组织上看，甚至比成功会话更好。

它在 `main.ts` 里注册事件：

```ts
world.afterEvents.itemUse.subscribe((event) => {
  if (!isDiamond(event.itemStack?.typeId)) {
    return;
  }

  const player = event.source;
  if (player) {
    tryStart(player);
  }
});
```

然后在 `pong.ts` 里启动：

```ts
export function startGame(player: Player): number {
  // 初始化游戏、绘制球拍、绘制球……

  ctx.every(LOOP_KEY, TICK, step);
  return repaired;
}
```

这套写法符合正常开发者对事件驱动游戏的理解，也符合项目引导模型使用受管调度器的方向。

**但恰恰是这个正常写法，当前 Addon 无法正确支持。**

## 二、第一个根因：工作区执行结束时，框架主动杀死了未来的循环

这是整个问题中最重要的一处。

另一个代理定位到了：

```ts
if (!this.live()) throw new Error("cancelled");
```

我也核对了实际构建产物 `dist/scripts/main.js:3143`，确实对应这一行。

但还需要继续追问：

**为什么这个 owner 会被取消？是谁取消的？**

答案是工作区执行器自己。

### 1. 工作区实际上走的是一次性执行入口

`services/agent/tools/run_workspace.py:87`

```python
outcome = await ctx.deps.dynamic_js.execute(
    ctx.deps.connection_id,
    ctx.deps.player_name,
    code=code,
    mode="function",
    ...
)
```

`run_workspace` 虽然有 `deployment_id`，但底层依然调用 `eval_execute`，不是持久事件部署。

### 2. Addon 只检查当前已经创建的调度任务

`execute.ts:313`

```ts
const schedules = businessFailure
  ? []
  : publishTimers(...);

committed = schedules.length > 0;
```

继续看 `timers.ts:118`：

```ts
const progress = timerOwner.scheduler.snapshot();

if (!progress.length) return [];
```

问题就在这里。

模型执行工作区时，只注册了钻石使用事件。

这时候玩家还没有使用钻石，自然也没有调用：

```ts
ctx.every(...)
```

因此：

```text
schedules.length = 0
committed = false
```

### 3. 执行器在返回成功回执时取消 owner

`execute.ts:348`

```ts
finally {
  if (!committed) cancelTimerOwner(timerOwner);
}
```

这意味着当前实际执行流程是：

```text
run_workspace()
    │
    ├── 创建调度上下文 ctx
    ├── 注册原生 itemUse 事件
    ├── 注册原生 playerInteractWithBlock 事件
    │
    ├── 检查当前调度数量：0
    ├── committed = false
    ├── cancelTimerOwner()
    │
    └── 返回 executed 成功

          玩家稍后使用钻石
                   │
                   ▼
          原生事件监听仍然存在
                   │
                   ▼
          初始化游戏，画球、画球拍
                   │
                   ▼
          ctx.every(...)
                   │
                   ▼
          Error: cancelled
```

这也解释了为什么你的场地上会出现：

- 三格绿色球拍；
- 三格红色球拍；
- 中心的一颗荧石；
- 但是球永远不动。

因为绘制代码在 `ctx.every` 之前执行。

**这是一个确定的框架生命周期 bug，不需要玩家断线、不需要触发 `#stop`、不需要世界重载就能复现。**

## 三、第二个根因：模型使用了不存在的 SAPI，而项目编译器没有发现

前三个版本的 `pong.ts` 第 58 行都是：

```ts
function owner(): Player | undefined {
  return state.owner
    ? world.getPlayer(state.owner)
    : undefined;
}
```

`World` 没有 `getPlayer()`。

项目当前声明的 `@minecraft/server` 版本是 `2.8.0`，本地安装的类型声明以及微软官方 World API 都提供 `getPlayers()` 和 `getAllPlayers()`，没有这个单数方法。

失败会话里，模型直到最后才通过运行时探测发现：

```json
{
  "getPlayer": "undefined",
  "getAllPlayers": "function",
  "getPlayers": "function"
}
```

### 为什么 TypeScript 没有检查出来？

因为项目当前的 TypeScript 编译流程，本质上是：

```text
TypeScript 源码
    ↓
解析 Minecraft 模块导入
    ↓
生成运行时 shim
    ↓
esbuild 打包
    ↓
Guard 检查
    ↓
下发游戏
```

查看 `workspace.py:353`，当前主要生成这种绑定：

```js
export const world = __mc.world;
export const system = __mc.system;
```

随后通过 esbuild 打包。

**整个流程没有真正的 TypeScript 语义类型检查。**

我用项目已经安装的 Minecraft 类型声明，对还原出来的四个版本做了实际类型检查。

结果：

```text
v1/pong.ts(58,30): error TS2551:
Property 'getPlayer' does not exist on type 'World'.

v2/pong.ts(58,30): error TS2551:
Property 'getPlayer' does not exist on type 'World'.

v3/pong.ts(58,30): error TS2551:
Property 'getPlayer' does not exist on type 'World'.
```

第四版通过了。

也就是说，**这个错误本来在第一次下发前就能发现，完全不需要用户进入游戏替模型调试。**

而现在模型收到的是：

```json
{
  "compile_status": "succeeded",
  "preflight_status": "succeeded",
  "ok": true
}
```

编译器给了模型一个过于乐观的信号。

## 四、第三个根因：模型的自救代码制造了永久报错循环

这里另一个代理分析得对。

在你反馈“报错了”之后，模型没有拿到实际异常，只能猜测，于是增加了一个 fallback：

```ts
function startLoop(): string {
  try {
    ctx.every(LOOP_KEY, TICK, stepGuarded);
    return "ctx.every";
  } catch (err) {
    intervalHandle = system.runInterval(
      stepGuarded,
      TICK
    );
    return "runInterval";
  }
}
```

由于前面的 owner 已经被取消，所以这个 fallback 必然触发。

接下来：

```ts
function stepGuarded(): void {
  try {
    step();
  } catch (err) {
    reportError("循环", err);
    stopGame("游戏中断", "脚本出错");
  }
}
```

看起来处理了异常，但 `reportError` 又调用了：

```ts
const player = owner();
```

而 `owner()` 使用的正是错误的 `world.getPlayer()`。

实际异常链：

```text
system.runInterval
    ↓
stepGuarded()
    ↓
step()
    ↓
owner()
    ↓
world.getPlayer() 报错
    ↓
catch
    ↓
reportError()
    ↓
owner()
    ↓
world.getPlayer() 再次报错
    ↓
异常逃逸，stopGame 没有执行
    ↓
4 tick 后再次重复
```

这就是一直刷屏的直接原因。

更严重的是，这个原生循环没有被工作区部署注册表管理。后续重新下发修好的第四版，也无法自动清理此前的错误循环和原生事件监听。

## 五、我做的离线对照实验

为了区分究竟是模型写错、循环抽象有问题，还是两者共同造成，我使用真实的 Addon 执行代码进行了变量控制。

这些不是根据源码推测的结果。

| 实验 | 实际结果 |
|---|---|
| 第一版原始工作区 | `cancelled`，0 个运行计时器 |
| 第二版原始工作区 | `cancelled`，0 个运行计时器 |
| 第三版增加原生 fallback | 20 tick 内报错 5 次 |
| 第四版修正玩家查询 | 球移动，但仍使用非受管原生循环 |
| 第二版仅修正 SAPI | **依然 cancelled** |
| 第二版仅保持调度上下文存活 | 循环启动，第一拍因 `getPlayer` 失败 |
| 第四版保持调度上下文存活 | **ctx.every 正常执行 5 拍，球成功移动** |
| 成功会话原始钻石游戏 | 正常移动 |
| 成功会话仅将启动调用换为 `ctx.every` | **同样正常移动** |
| 第三版运行后重新下发第四版 | 旧错误循环继续执行 |
| 第四版下发后再次触发钻石 | 3 个原生计时器同时运行 |

还有一个很有价值的实验。

我让持久事件部署在事件触发后启动 `ctx.every`，然后让循环内部主动抛出错误。

实际循环已经失败并停止，但查询部署状态得到：

```json
{
  "runtime_status": "ready",
  "hits": 1,
  "successes": 1,
  "failures": 0
}
```

这说明项目现有的错误统计，连受管事件部署的后续循环异常都没有完整反映。

全部 15 项诊断回放通过。这里的通过指成功复现预期故障和对照结果，使用的是模拟游戏环境，尚未进行基岩版实机复验。

## 六、现在这个循环抽象，到底利不利于模型发挥？

我的判断是：

**抽象的目标是对的，但现在抽象的边界划错了。**

目前项目提供了：

```ts
ctx.every()
ctx.after()
ctx.batch()
ctx.stop()
ctx.status()
```

这些能力本身有价值。

它解决了模型手写循环时容易出现的：

- 重复启动；
- 计时器泄漏；
- 异步回调重入；
- 批量操作失控；
- 无法停止旧任务。

但当前只抽象了计时器，没有抽象整个脚本的运行生命周期。

模型面对的是这样一套割裂的环境：

| 能力 | 当前情况 |
|---|---|
| 游戏逻辑 | 原生 SAPI |
| 玩家获取 | 原生 SAPI |
| 方块操作 | 原生 SAPI |
| 事件监听 | 原生 SAPI 或项目部署接口 |
| 周期调度 | 项目自定义 ctx |
| 原生计时器 | 部分路径受管，部分不受管 |
| 工作区部署 | 基于一次性执行 |
| 生命周期 | 根据执行结束时有没有计时器判断 |
| 后续异常 | 部分记录，部分完全不可见 |

这让模型必须理解大量项目内部实现细节，才能写出可靠代码。

而且现有 `script-workspace/SKILL.md` 告诉模型：

> 正式游戏用 `run_workspace` 传稳定 `deployment_id`，成功注册后整体替换该部署。

模型确实传了稳定的 `pong-fantong`。

但框架实际并没有管理它注册的原生事件，因此没有实现模型理解中的整体替换。

这是**工具契约与实际行为不一致**。

### 我不建议删除 `ctx.every`

更不建议重新允许模型随意使用裸 `system.runInterval`。

成功会话之所以成功，并不是原生循环天然更适合模型，而是当时采用的事件部署入口具有合适的生命周期。

我的对照实验已经证明，同一份成功游戏代码，在合适的生命周期内使用 `ctx.every` 也可以正常工作。

## 最终判断

我不建议你进一步收紧模型的编程自由度，也不建议为了提升成功率不断往 Skill 里塞规则和游戏模板。

这两条会话已经证明，模型具有编写完整乒乓球游戏的能力。它甚至能够处理碰撞、计分、电脑难度、球拍跟随和多文件工程。

真正拖累它的是：

1. **框架给出了无法兑现的生命周期承诺。**
2. **编译成功无法保证 SAPI 使用正确。**
3. **游戏报错之后，模型看不到真实错误，只能猜测修复。**
4. **错误的修复版本无法被可靠替换和清理。**

我最推荐的项目方向是：

**保留原生 SAPI 的表达能力，保留受管调度器，把事件、循环、错误和版本全部纳入统一运行时；在执行前做真实类型检查，在执行后把实际错误反馈给模型。**

这比换模型、加提示词、增加重试次数，或者删除循环抽象更能解决根本问题。

本次只做了根因调查和离线验证，没有修改项目源码或游戏工作区。
