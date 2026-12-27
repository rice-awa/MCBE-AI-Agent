# B · 交付批次

- [ ] 固定双人并发、旧读覆盖、同名新建和快照途中修改的失败用例；核对已安装 Harness API 与现有测试，不改已安装依赖。
- [ ] 先接入文件提交与多文件组可见性，完成取消、磁盘失败、进程重启与草稿恢复测试；确认不同文件实际并发、同文件冲突后可重读合并。
- [ ] 把运行与导出切到同一快照边界，覆盖默认/自定义/独立入口、依赖错误、路径逃逸及两个独立调度；验证编译期间仍可写。
- [ ] 成组移除旧锁工具、预算续租、应用清理和导出租约；更新配置示例、配置说明、AGENTS、提示、`skills/script-workspace`、`skills/addon-export`、工具开关测试与 Unreleased。旧配置启动和历史可读。
- [ ] `.venv/bin/python -m pytest tests/test_workspace_*.py tests/test_export_*.py tests/test_agent_budget.py tests/test_script_preflight.py`；按修改的工具注册与配置文件补跑相邻测试。回退时停写并保留草稿与已发布源码，整体恢复旧门禁和调用方。
- [ ] 双人实机分别运行、更新、停止；再接入共享入口并导入导出包，检查两个玩法和共享资源。未实机验证。
