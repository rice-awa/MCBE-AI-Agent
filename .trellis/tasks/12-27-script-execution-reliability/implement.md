# C · 交付批次

- [ ] P0：在替换包之前核对历史回执、当前世界加载包、构建来源及能力字段；保留未知项。按 `docs/build-addon.md` 对照产物，必要时列出 SDK 依赖和恢复条件。未实机验证。
- [ ] P0：用脱敏的四例及相应负例复现当前判定，记录 Host/Addon、下发与执行的区别；与 A 对齐内部审计字段。
- [ ] P2：先完成两端计数循环共享边界用例，再调整已知调度回调的工作量核算。独立核对 JS/TS 类型诊断及对象写法，补充最短可行示例。
- [ ] `.venv/bin/python -m pytest tests/test_dynamic_js_{guards,tools,gateway}.py tests/test_script_{preflight,feedback,model_view}.py tests/test_workspace_execution.py`；`(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)`。核对两端一致、错误仍定位准确、编译包与测试候选一致。
- [ ] 实机在受控世界核对匹配构建、两例有限遍历、受管回调首拍和具体效果；停用测试部署并确认清理。未实机验证。
- [ ] 在 `docs/dynamic-js.md`、构建排查说明和 Unreleased 记录实际支持范围及迁移条件；按四例汇总首次判定和改写次数，未解决的保留原因。
