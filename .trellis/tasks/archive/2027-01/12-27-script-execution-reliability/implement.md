# C · 交付批次

- [x] P0：在替换包之前核对历史回执、当前世界加载包、构建来源及能力字段；保留未知项。见[单人实机结果](../12-27-harness-audit/evidence.md#单人实机结果)。
- [x] P0：用脱敏的四例及相应负例复现当前判定，记录 Host/Addon、下发与执行的区别；与 A 对齐内部审计字段。
- [x] P2：先完成两端计数循环共享边界用例，再调整已知调度回调的工作量核算。独立核对 JS/TS 类型诊断及对象写法，补充最短可行示例。
- [x] `.venv/bin/python -m pytest tests/test_dynamic_js_{guards,tools,gateway}.py tests/test_script_{preflight,feedback,model_view}.py tests/test_workspace_execution.py`；`(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)`。核对两端一致、错误仍定位准确、编译包与测试候选一致。Python 复用主树解释器，加 `-o asyncio_default_test_loop_scope=session` 和 `tests/test_skills.py::test_loop_diagnostic_can_be_fixed_without_relaxing_guards`；435 通过，3 项分别复跑通过（一次检查器超时，另两项由 A、B 更新断言后复验）。Addon 411 通过，`pnpm build`、`pnpm lint` 通过。共享依赖使用 `pnpm_config_verify_deps_before_run=false`，Vitest 限 2 workers。
- [x] 实机在受控世界核对匹配构建、两例有限遍历、受管回调首拍和具体效果；停用测试部署并确认清理。见[单人实机结果](../12-27-harness-audit/evidence.md#单人实机结果)。
- [x] 在 `docs/dynamic-js.md`、构建排查说明和 Unreleased 记录实际支持范围及迁移条件；按四例汇总首次判定和改写次数，未解决的保留原因。
- [x] 复审：两端识别只读上下文字段，保留重绑定和写入限制，补工作区编译边界与文档。Python 定向 140 项、Addon 416 项、构建与 lint 通过；重建脚本的 guard 与 123 条共享用例一致。
