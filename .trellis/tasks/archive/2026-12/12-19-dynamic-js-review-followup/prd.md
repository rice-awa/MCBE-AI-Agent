# 动态 JS 复审修复：独立构建、停用回执与个人调度

让管理员拿到能独立构建的工程，知道哪次操作已经生效，并在下一轮仍能判断自己的调度是否存在。

依据：[PR #52 合并后复审](../../../../../.trellis/archive/reviews/dynamic-js-f292dd6-review.md)（`dev` / `f292dd6`）。本轮跟进 2 项 P1、5 项 P2。报告中的 539 项 Python 和 184 项 Addon 测试是修复前基线，未覆盖这七个反例。

## 验收条件（Acceptance Criteria）

### P1：先解决构建失败和停用误判

- [x] **R1 · P1**：`helper.ts` 导出 `x = 42`，`main.ts` 用 `import { x } from "./helper.ts"` 并输出它。预检返回 `checked`，runtime、dev 均导出成功。移走原工作区后，dev 的 `npm run build` 退出码为 0，`dist/scripts/main.js` 含该值；runtime 的入口也使用同一值。保留 JS、JSON 导入能力。
- [x] **R2 · P1**：旧存档占满 24 KiB（24,576 B），写不下停用状态时，原任务仍运行，存档不变。`disable_js_deployment` 保留失败状态与 `STORAGE_BUDGET_EXCEEDED`，提示“未能保存停用状态，原先运行的任务仍在运行。请先确认并删除不再需要的部署，释放空间后再停用。”发布时出现同一原因码、其他停用失败及存储未知不套用此提示。

### P2：个人订阅、调度和操作结果

- [x] **R3 · P2**：个人监听 `world.beforeEvents.entityItemPickup` 设置 `__ev.cancel = true`。本人拾取时回调返回前 `cancel` 已为 `true`，`hits / filtered / successes` 为 `1 / 0 / 1`。旁人和非玩家分别触发时各被过滤一次，均不取消。`playerBreakBlock` 对照仍正常。
- [x] **R4 · P2**：下一轮模型可区分 `size:0, schedule_size:1, truncated:true` 与两个总数均为零的列表，即使 `entries`、`schedules` 都为空。未知总数不补零，历史保留工具调用配对，不含实例 ID、执行标识或故障正文。
- [x] **R5 · P2**：`execute_js` 以 `" 计时 "` 注册调度，回执为 `executed`，列表显示 `计时`，同一玩家用 `target="schedule"` 可停用它。纯空白 ID 零派发，省略 ID 仍是本轮临时任务；执行标识不匹配时仍判未知。
- [x] **S1 · P2**：只让发布后的快照退出抛出 `OSError`，工具仍返回成功和实际路径，双包 manifest 可读，清理异常有单独警告，不提示“导出未开始”或要求重试。快照创建失败仍返回 `IO_ERROR` 且无新产物，已有失败原因不被清理错误覆盖。
- [x] **S2 · P2**：同一 key 再取消一次，本次仅发一次 `eval_unsubscribe`，收到 `removed:false` 后工具返回 `NOT_FOUND` 和 `remote_receipt:true`，审计保留 `NOT_FOUND`，进度记为 `failed`。未授权时零桥请求，进度为 `not_sent`。

## 范围

沿用[上一轮修复](../../../12-19-script-workspace-repair/prd.md)的权限、存档与回执约束。随 R5 去掉 `execute_js` 对 `read_skill` 的静态推荐，文案不阻塞验收。人工错包、账本扩容、审计缺省值重构不在本轮范围。

双玩家、世界重载、独立包导入与发布 smoke **未实机验证**，沿用 [T12 验收表](../../../12-19-script-world-acceptance/evidence.md)，需授权的备份测试世界和两名玩家。
