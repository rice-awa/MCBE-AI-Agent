# A · 交付批次

- [ ] P0：建立列表精简、忙锁、脚本注册、未知执行和类型失败的原始/模型双份夹具；修改回执生产或精简点，核对 `agent_core.py`、`budgets.py`、`dynamic_js/public.py` 及工具描述，不改原始审计证据。
- [ ] P1：用离线 FunctionModel 捕获多次请求，对照 SQLite 落库及 API；补齐缺失标记和关联，覆盖 span 晚到、同名并行、重复 ID 歧义、中断及历史裁剪。确认接口旧字段含义不变。
- [ ] P1：实现 `tools/audit/web/src` 的轨迹、模型上下文、内部事件三个视图与互相定位；更新 `docs/audit-platform.md`、相关 Skill 和 Unreleased。
- [ ] 后端：`.venv/bin/python -m pytest tests/test_script_model_view.py tests/test_agent_budget.py tests/test_audit_{api,exporter,integration,store,trajectory}.py tests/test_interrupted_history.py`，核对脱敏与关闭开关。
- [ ] 前端：`(cd tools/audit/web && pnpm build)`；打开实际审计页，逐次切换完整/差异、展开工具、检查旧请求和运行中状态，记录截图或可复现步骤。失败时退回展示与读取改动，保留原始数据。
