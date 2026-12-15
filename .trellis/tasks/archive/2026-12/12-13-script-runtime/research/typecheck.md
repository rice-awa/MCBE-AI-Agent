# 类型实验：哪些能拦、哪些会误伤

2026-12-13，基线 `b6c1245`。本地 Node 22.23.5，TypeScript 5.9.3。`config/templates/addon/compat.json`、Addon manifest、实际 `@minecraft/server` 2.8.0、`@minecraft/server-ui` 2.1.0 一致；声明依赖 `@minecraft/common` 1.2.0、`@minecraft/vanilla-data` 1.26.13。`server/index.d.ts:21330,21518` 是 `World.getAllPlayers/getPlayers`；15284 是 `ItemUseAfterEventSignal.subscribe`，21999 是 `WorldAfterEvents.itemUse`。`@minecraft/agent` 是项目 shim，不是 npm 游戏模块。

## 工作区

四个入口分别指向同版 `court.ts` 和 `pong.ts`。临时 `agent.d.ts` 只引入真实 `ReturnType<Scheduler['context']>`；`tsc --noEmit --strict --skipLibCheck --moduleResolution bundler --module esnext --target es2022 --types @minecraft/server agent.d.ts v*/main.ts`。唯一诊断如下：

```text
v1/pong.ts(58,30): error TS2551: Property 'getPlayer' does not exist on type 'World'. Did you mean 'getPlayers'?
v2/pong.ts(58,30): error TS2551: Property 'getPlayer' does not exist on type 'World'. Did you mean 'getPlayers'?
v3/pong.ts(58,30): error TS2551: Property 'getPlayer' does not exist on type 'World'. Did you mean 'getPlayers'?
```

v4 通过只说明 SAPI 成员存在：它仍保留 fallback。类型系统并不知道部署生命周期；必须另做资源归属检查。诊断中的 `getPlayers` 返回数组，不能自动替换成对单个 Player 的调用。

## 动态 JS

在进程内用 TypeScript `createProgram`、临时 CompilerHost 和官方声明建立虚拟 `.js` 与 `.d.ts`，启用 `allowJs/checkJs/noEmit`，目标 ES2022、`types: []`、不引入 DOM。把 `world` 绑定为 `typeof import('@minecraft/server').world`。事件回调第一参从 `Parameters<Parameters<typeof world.afterEvents.itemUse.subscribe>[0]>[0]` 得到，作为 JSDoc 的 `__ev` 类型。实验不执行模型 JS。另用 tsc 复核宽松空值模式。

|样本|实测诊断|
|---|---|
|`world.getPlayer('Steve')` 或 `const w=world; w.getPlayer('Steve')`|TS2551|
|自定义对象的同名方法、`world.getAllPlayers().find(...)`|无|
|`world.getDimension(7)`|TS2345，number 不是 string|
|itemUse 读取 `__ev.player.name`|TS2339，ItemUseAfterEvent 不含 player|
|itemUse 读取 `__ev.source.name`，方块交互读取 `__ev.player.name`|无|
|`process.env` / `document.body`|TS2591 / TS2584。不要把编译器建议安装 Node/DOM 类型当作修复。|
|`const k=String('getPlayer');world[k]('Steve')`|无；动态索引不是存在性证明。|
|26 T8/M3 原脚本，严格空值|TS2322 三次（初值 null 的 ball、pp、pa），TS18047 两次（s.pp）。|
|同一脚本，JS 关闭严格空值|无。错误对照仍产生 TS2551 / TS2345 / TS2339。|

决策：工作区 TS 保留语义及严格空值诊断；动态 JS 采用兼容空值策略。不要按 TS2322 整类放行，也不要禁用 `checkJs`。只对明确错误作阻断；动态不确定性由运行时承接。实验只验证编译器行为，尚未测量发布环境下的冷/热延迟、资源上限和无 Node 安装路径。

参考：Context7 `/microsoft/typescript` 的 CompilerHost / createProgram 示例、`/microsoft/typescript-website` 的 allowJs/checkJs、`/microsoftdocs/minecraft-creator` 的 World。后者无单独 2.8.0 索引，因此签名以本仓库实际版本声明与现场探测为准。另见 [SAPI 调度调研](../../12-13-long-running-agent/research/sapi.md)。
