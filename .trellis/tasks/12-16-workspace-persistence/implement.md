# B｜执行与验证

- [ ] **B1/B5 契约**：从含 A 接口的最新 dev 建 `feature/workspace-persistence`。先固定旧调用、预检、开关与未知回执测试；明确工具参数、进度意图、Host 契约、Addon 负载及查询返回。与 beforeEvents 任务核对共享文件。
- [ ] **B2/B3 存储**：补旧事件记录和混合记录夹具；覆盖 UTF-8 边界、未知版本、损坏、写入拒绝与读回不符。验证失败候选不会顶掉旧版，失败回退可观察。
- [ ] **B2/B3 运行**：复用受管调度与监听，接入启动、恢复、替换和管理；清空运行时，仅保留世界属性，测试无 Host 初始化、重复就绪、并发停用和删除、单项异常及离线命令拒绝。
- [ ] **B4 反馈**：接入 A 的实例关联与补查。更新工具说明、`skills/script-workspace`、`skills/dynamic-js`、提示词及中英文动态 JS 指南。以“回复后继续”和“重开世界仍运行”对照验证，断言不混淆 schedule 与 world。
- [ ] **离线验收**：`.venv/bin/python -m pytest -q tests/test_workspace_execution.py tests/test_dynamic_js_tools.py tests/test_dynamic_js_gateway.py tests/test_script_feedback.py tests/test_agent_prompts.py`；`(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)`。使用合规小型夹具，不直接运行私人工作区代码。
- [ ] **实机与回退**：获授权测试存档内记录世界、ID、版本、实例和资源数。断开 Host 后保存退出再进入，实际观察首拍与事件；重连核查列表，替换、停用、删除、再次重载，确认旧事件正常并只清理测试资源。未实机验证。
