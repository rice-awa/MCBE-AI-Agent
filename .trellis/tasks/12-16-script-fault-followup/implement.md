# A｜执行与验证

- [ ] **A1 基线**：从最新 dev 建 `feature/script-fault-followup`。用可控异步屏障和 FunctionModel 在工具返回、最后一个文本增量、run 清理前后发相同异常，先复现“已收到、无人消费”。禁止依赖固定 sleep。
- [ ] **A3 归属**：扩展发布账本与会话绑定，统一确认、补查、去重和认领；覆盖通知先于回执、切换、撤权、重连、停用及同 ID 新实例。
- [ ] **A2 预算**：调整请求级注入和裁剪预留，加入 357 + 107、显式小预算、超长错误与取消用例。核对实际模型输入及历史，不能仅断言 selected。
- [ ] **A1/A4 唤醒**：接入玩家串行队列与收尾复查，验证自然请求优先、额外请求上限、禁工具、冷却、停止、超时、断线和队列满。补齐开关、示例与配置测试。
- [ ] **A5 交付**：接通私聊与审计，核对原请求终态、送达标记、无广播及审计关闭路径；更新开发说明和 Skill。回退演练：关闭主动处理后自然注入仍在。
- [ ] **离线回归**：`.venv/bin/python -m pytest -q tests/test_script_feedback.py tests/test_steering.py tests/test_reminders.py tests/test_agent_budget.py tests/test_dynamic_js_gateway.py tests/test_gateway_v2.py tests/test_audit_api.py tests/test_audit_trajectory.py tests/test_cli_config_validation.py`。新增用例纳入对应模块。
- [ ] **实机**：在获授权测试世界制造一次可控延迟异常；记录原请求、接收、模型消费、玩家收到时间及次数，与另一玩家对照，清理测试部署。未实机验证。
