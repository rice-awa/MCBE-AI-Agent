# 脚本生命周期离线验收

## T02 · 满额停用

基线 `d9a77d9`，本工作树未提交。夹具：`tests/bridge/eval-workspace-deployments.test.ts` 的 shared 24 KiB、full legacy、guarded workspace。

- schema 1 短时间戳事件与含中文、emoji、双引号的工作区混合；先按停用后的 UTF-8 JSON 定长。修复前多 1 B 的替换仍成功。修复后 24,556 B 发布成功，替换被拒且原属性不变，入口次数、任务数均为 1；逐条停用后 24,576 B，重载后监听、任务均为 0。
- 旧版满额的两个事件在停用失败时仍有 2 个监听，原属性未被改写。修复前只报超额；修复后提示仍在运行及删除闲置部署释放空间。主动删除一项后可停用另一项，监听降为 0。
- 新发布与恢复均在候选入口拒绝非法代码，没有写入测试标记。相邻回归覆盖事件准入、写失败、回读不符与回滚未知、候选停用后迟到。有效预算见 [动态 JS 指南](../../../../../docs/dynamic-js.md)。

## T03 · 超时监视器

同一基线，夹具：`eval-execute.test.ts` 的 frees the execution slot 和 `eval-workspace-deployments.test.ts` 的 disarms failed watchdog。

- 首次 clearRun 抛错，修复前临时与跨轮执行均以 restricted 异常退出；工程入口旧回调将 runTimeout 调用从 1 次增至 2 次。修复后主动重放回调不再排队，活动执行表清零，下一次请求成功。
- 临时、跨轮、持久发布和重载恢复推进 3,100 ms 后重放回调，随后 40 ms 周期计数均增长 1；同名替换后重复调用旧回调不影响新任务。相邻回归覆盖真实超时、取消、断线与业务失败。

在 `MCBE-AI-Agent-addon/` 运行 `node_modules/.bin/vitest run tests/bridge/eval-{execute,workspace-deployments,guards,deployments,lifecycle,timers}.test.ts`，6 文件 136 项通过；`node_modules/.bin/tsc --noEmit --pretty false` 通过。pnpm exec 触发重装链接依赖并报 ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY，因此直接使用共享依赖的可执行文件。未实机验证。

## T04 · 迟到回执

`tests/fixtures/deployment-stop.json` 由 Addon script-replay 校验生产、Host `test_late_stop_only_notifies_new_publisher` 消费。屏障延迟停用和删除，在 Admin 的旧请求返回前由 Alex 发布 v2 或重建 v1。旧实现误退休新发布，修复后只按原世界、目标、ID 和 stopped_execution_id 核销。旧实例错误被拒，重复的新错误仅触发一次模型消费、一次发往 Alex 的私聊提交。见父任务集成结果。
