# 实施与验证

基线和合并目标均为 `feature/long-running-agent`，沿用已有 Addon 和 Gateway。

- [x] 复用 `AgentApplication._world_ids`，同轮进度与工作区不重复查身份。
- [x] 在世界级绑定中组装文件能力、运行入口、锁和导出器；编译器只在启动时准备一次。
- [x] 使用 FunctionModel 驱动文件工具，在两个世界写入和导出同名文件，验证断线、重连、未知身份、并发首轮及旧目录保留。见 `tests/test_workspace_tools.py`。
