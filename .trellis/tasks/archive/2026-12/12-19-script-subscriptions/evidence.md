# 个人订阅与查询离线验收

## T07 · 信号与精确取消

基线 `d9a77d9`，本工作树未提交。按已安装的 `@minecraft/server@2.8.0` 声明核对玩家字段和普通实体字段。

- `eval-subscriptions.test.ts`：修复前 scriptEventReceive、entityHitEntity、entityHurt 的本人事件均未写入测试标记。修复后三类各命中 6 次，过滤 4 次，成功和失败各 1 次；缺失、仅带姓名、非玩家和他人均不派发，目标为本人也不冒充攻击者。列表不带他人姓名，公开投影保留 filtered。beforeEvents 同步取消与旁人隔离回归通过。
- `test_dynamic_js_gateway.py`：修复前截断列表导致长 key 误报 NOT_FOUND；修复后每次只发一次 eval_unsubscribe，重复取消返回 NOT_FOUND，未授权零请求，另一名管理员只能删除自己名下的 key。迟到回执只退休旧执行。
- `../../.venv/bin/python -m pytest -q tests/test_dynamic_js_gateway.py tests/test_dynamic_js_tools.py` 110 项通过；随后补回独立管理员用例，追加 `-k another_admin_cannot`，1 项通过。未实机验证。

## T08 · Addon 列表

60 KiB 预算内放入 160 个长中文 key 和 8 个调度，列表未返回末项且调度返回不足 8 个，仍保留本人 owner、size=160、schedule_size=8 和 truncated=true。未指定玩家的列表不返回全世界订阅数量。直接删除末项后同名他人记录仍在。

在 Addon 目录执行 `node_modules/.bin/vitest run tests/bridge/eval-subscriptions.test.ts tests/bridge/eval-lifecycle.test.ts tests/bridge/script-replay.test.ts`，51 项通过。

## T08 · 本轮清理和截断

`test_no_cleanup_before_dispatch` 和 `test_registry_preserves_scoped_totals` 修复前 7 项失败：三种拒绝均多发 eval_cleanup，四种列表均丢失 schedule_size。修复后 7 项通过；`test_mixed_turn_keeps_one_cleanup_after_rejection` 两种顺序均为订阅、执行各一次，正常返回或在途取消后再本地拒绝，整轮一次清理。本人总数只采信匹配的 owner。进度仅根据返回的匹配调度及成功 tick 对账，未列出的记录保持原状。

## T10

见 [白名单与正文实测](evidence-t10.md)。
