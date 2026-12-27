# A · 交付批次

- [x] P0：建立列表精简、忙锁、脚本注册、未知执行和类型失败的原始/模型双份夹具；修改回执生产或精简点，核对 `agent_core.py`、`budgets.py`、`dynamic_js/public.py` 及工具描述，不改原始审计证据。
- [x] P1：用离线 FunctionModel 捕获多次请求，对照 SQLite 落库及 API；补齐缺失标记和关联，覆盖 span 晚到、同名并行、重复 ID 歧义、中断及历史裁剪。确认接口旧字段含义不变。
- [x] P1：实现 `tools/audit/web/src` 的轨迹、模型上下文、内部事件三个视图与互相定位；更新 `docs/audit-platform.md`、相关 Skill 和 Unreleased。
- [x] 后端：`.venv/bin/python -m pytest tests/test_script_model_view.py tests/test_agent_budget.py tests/test_audit_{api,exporter,integration,store,trajectory}.py tests/test_interrupted_history.py`，核对脱敏与关闭开关。
- [x] 前端：`(cd tools/audit/web && pnpm build)`；打开实际审计页，逐次切换完整/差异、展开工具、检查旧请求和运行中状态，记录截图或可复现步骤。失败时退回展示与读取改动，保留原始数据。

## 验证记录（2026-12-27）

- 上述后端用例加 `test_harness_audit.py` 和网关注册、订阅归属两项定向回归：148 通过。含离线 FunctionModel 请求与 SQLite、API 对照，迟到根 span、重复 ID、嵌套截断及脱敏回归。
- `node --experimental-strip-types --test dev/*.test.mjs`：17 通过，含跳过辅助请求定位下一轮首个模型请求。`pnpm build` 通过并刷新静态页。
- Chromium 只读回看 `355758fb`：从 `list_js_deployments` 跳到第 2 次请求，确认 hits 说明只在内部回执。切至第 4 次请求与第 3 次对比，新增 7 个 part，忙锁建议与远端拒绝分别可见。返回工具，展开内部事件首个 `execute_js`，核对旧规则提示、往返 884.19 ms 和执行 0 ms。
- 在 1320×880 和 390×844 检查布局，覆盖无 span 和运行中样本。联合离线样本显示 MCBEWS/2 与协商特性，Addon 构建、Guard 版本及脚本能力仍为未知。未实机验证。
