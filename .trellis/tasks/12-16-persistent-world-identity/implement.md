# 执行与验证

- [ ] **复现与定位**：按 design.md 采集同一存档退出前、重进后首次解析的对照记录，注明实际行为包、Host 版本和根目录是否相同。缺实机时保留此项未完成。当前 `adb devices` 无连接设备，未实机采集。
- [x] **Addon**：先补回归用例，模拟保留存档属性但重建脚本运行时，覆盖已有 ID、首次初始化、损坏值、读写异常、静默写入失败及回读不一致。按证据修复持久化环节并标明身份来源。
- [x] **Host**：验证网关与工作区绑定结果可追踪。补测并发首轮、断开后重新解析、异常后重试、无身份仍可聊天、不同世界隔离。保留既有工作区和进度契约。
- [x] **离线检查**：运行下列检查并记录结果。更新身份排查文档，说明如何区分部署记录、世界 ID 和本地源码目录。结果：pytest 39 passed；Addon vitest 245 passed；pnpm build 成功。
- [ ] **实机验收（未实机验证）**：未连接设备，未实机验证。在测试世界 A 写入唯一标记文件，记录 workspace_status 的 world_id；仅断开重连一次，再正常保存退出并重进两次，第二次前重启 Host。每轮读出上一轮标记后追加新标记。新建 B 验证 ID 不同且无 A 文件，返回 A 核对完整内容。记录各轮身份来源、UUID、文件结果及失败阶段。

## 离线检查（仓库根目录）

```bash
python -m pytest -q tests/test_workspace_tools.py tests/test_progress.py tests/test_long_run_acceptance.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
```

现有 `tests/test_workspace_tools.py::test_world_workspace_isolation_and_reconnect` 预设重连返回相同 ID，只能覆盖 Host 端。不得以此替代存档重载验收。
