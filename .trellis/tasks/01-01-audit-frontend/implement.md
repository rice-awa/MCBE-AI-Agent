# 审计前端：修复多人请求状态与 Token 用量展示：实施清单

[需求与验收](prd.md) · [修复设计](design.md)

## 请求状态与列表刷新

- [x] A1：在 `tools/audit/web/src/store.ts` 对照 `scheduleListRefresh()`、首次加载、搜索、重连与 `view` 分支。先用可控的两名玩家事件复现切回不请求，再合并读取入口。
- [x] A2：给统计、请求、会话及追加路径补失效检查。用可控延迟让旧查询最后成功、最后失败，覆盖旧页追加与当前首次加载交错。新增相邻 Node 回归用例，不引入新的测试框架。
- [x] A3：在 `components/RequestTable.tsx` 与 `App.tsx` 接上失败和重试。模拟连续事件间隔小于 300 ms、响应慢于 300 ms，验证不会一直取消，在最后一次事件后能追平。断线期间完成一轮再重连。
- [x] 用隔离审计库在真实浏览器执行 A1–A3，记录切换前后行、总数与顶栏。更新 `docs/audit-platform.md`、`CHANGELOG.md` 和 `tools/audit/static/index.html`。

## 主模型上下文与累计用量

- [x] B1、B4：从调查附录提取数值作为离线样本。给 `tests/test_audit_trajectory.py` 和 `tests/test_audit_api.py` 增加缺输入与显式 0 的区别，核对轨迹投影和前端契约。
- [x] B2、B3：在 `tools/audit/web/src/usage.ts` 整理调用明细，`stats.ts` 保留轮次合计。复用已有初稿的粒度切换，不照搬全量 `calls.at(-1)`。给 `dev/usage.test.mjs`、`dev/context.test.mjs` 增加辅助模型、切模、缺失和定位反例。
- [x] B1–B4：接入 `SessionHeader.tsx`、`Evidence.tsx`、`UsagePanel.tsx`、`UsageTrend.tsx`。在浏览器验证点选、悬停、返回和实时补拉，核对总量不随所选调用变化。更新审计指南、变更日志和静态页。
- [x] B5：使用隔离审计库走通双玩家跨视图流程。统一从最终源码重建静态页，不直接复制 `.worktrees/multiplayer` 的旧产物。

## 验证命令

```bash
pytest tests/test_audit_trajectory.py tests/test_audit_api.py tests/test_audit_context.py
(cd tools/audit/web && node --experimental-strip-types --test dev/*.test.mjs && pnpm build)
git diff --check
```

## 2027-01-01 复审结果

在 `.worktrees/multiplayer` 基于 `d7006fd` 构建单文件页面。用独立 SQLite 和本地审计服务在 Chromium 回放；只取原库请求时刻、用量与费用，替换玩家、会话及正文，两名玩家刻意使用相同的会话 ID。

- A1：基线从 221 条离开，甲结束、乙开始后切回仍为 221 条、甲 `RUNNING`，左栏运行点却在乙。修复后无须再发消息就显示 225 条、甲 `OK`、乙 `RUNNING`，左栏乙、顶栏 1；并发阶段顶栏 2。
- A2–A3：实测带词深链与切回、50 → 100 行分页、旧读延迟 650 ms 后成功或失败、空集与 500 重试。事件间隔 110 ms、响应额外延迟 480 ms，持续期间显示 229 条，结束后追至 240 条。关闭 SSE 连接，断线期间只更新数据库、不发新帧，重连后甲由运行中变为 `OK`。Node 回归另覆盖未落盘步骤的保留。
- B1–B4：4 轮 64 次，末轮 30 次输入合计 1,084,243。末次输入 42,725（469 + 42,256），输出 411，17:14:08 的回执在实时与重载后相同。点选 #1.1 显示 7,054，会话头仍为 42,725。按轮和按调用的输入 1,837,544、输出 18,234、合计 1,855,778、缓存读取 1,790,302、命中率 97.43%、费用 $1.8234168 均一致。缺末轮轨迹时仍保留累计总量，主模型输入为未记录。
- B5：甲用量页切回后看到乙正在运行，重新进入甲的请求，累计输入 707,183，末次为甲的 #3.4。复审发现从上下文页进入用量图时，隐藏账本的高度为零；修复后点击乙的 #4.30，实测第 4 轮标题与可见账本顶边对齐。
- Python 83 项、Node 39 项通过，TypeScript、构建和差异检查通过。检查了桌面布局及 390 px 宽用量页。
