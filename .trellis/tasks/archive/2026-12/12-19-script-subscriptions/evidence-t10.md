# T10 · 目录与读取权限

候选：script-repair 工作树，未单独提交。离线夹具为 `tests/test_agent_prompts.py::test_skill_access_tracks_offered_tools_and_revocation`，使用 AgentApplication 与 FunctionModel，采集实际工具名、提示与工具返回。

- 修复前：基线六组中五组失败。read_skill 分别配 execute_js、run_workspace、export_workspace 均返回 UNKNOWN_SKILL、available=[]；仅 workspace_status 或黑名单禁用 read_skill 时仍收到调用提示。未绑定世界组已正确拒绝。
- 修复后：七组通过。三组最小白名单分别读取 dynamic-js、script-workspace、addon-export；另验证 read_skill 加 workspace_status 可读工作区指南，未额外开放运行、导出或持久化工具。撤销同一会话玩家的管理员权限后，目录消失，读取被拒绝，旧正文替换为“历史指南已省略。”。
- 核对 `services/agent/preflight/generate.cjs`：工作区 ctx 来自 Scheduler.context。正文测试保留普通动态 JS 命令说明，排除工作区命令和内部查询入口；临时订阅与调度查 list_js_subscriptions，世界部署查 list_js_deployments；缺工具或列表截断缺项时不推断已停止。

执行 implement.md 中 T10 的五个测试文件：85 passed；Ruff 检查 services/agent/skills.py、tests/test_agent_prompts.py、tests/test_skills.py 通过。客户端未实机验证，见 T12。

补跑 `mypy --explicit-package-bases --follow-imports=silent services/agent/skills.py tests/test_agent_prompts.py tests/test_skills.py`，仅 tests/test_skills.py 既有模拟对象（object、SimpleNamespace）有 8 项 arg-type。收窄历史回执类型后，权限用例复测 7 passed。
