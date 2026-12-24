# T12 · 双玩家、离线重载与独立双包交付验收：执行与验证

**前置**：[工作区写锁、构建与导出](../archive/2026-12/12-19-workspace-export/prd.md)、[脚本执行、停用与回执](../archive/2026-12/12-19-script-lifecycle/prd.md)、[个人订阅、查询与工具提示](../archive/2026-12/12-19-script-subscriptions/prd.md)、[Gateway 与进度层职责重构](../archive/2026-12/12-19-script-boundaries/prd.md)。可先准备夹具，待相关接口及行为确定后串联验证。

## 批次清单

- [ ] 先核对授权、备份和版本，执行下列离线回放及 Addon 构建；缺设备只记录阻塞。（未实机验证，缺授权存档和双玩家）
- [ ] 按验收顺序跑 A/B 世界、双人过滤、停用重载、故障回执和实际交付；另按 AGENTS.md 执行发布所需 READY_V2、聊天、重连、分片及旧端拒绝 smoke。（未实机验证，缺授权存档和双玩家）
- [ ] 将各场景输入、预期、实际、证据路径和差异写入 evidence.md，逐条关联旧验收项，不追认历史未执行的测试。（未实机验证，缺授权存档和双玩家）

## 定向验证（仓库根目录）

```bash
.venv/bin/python -m pytest -q tests/test_script_feedback.py tests/test_script_replay.py tests/test_workspace_execution.py tests/test_export_runtime.py tests/test_export_dev.py
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/script-replay.test.ts tests/bridge/eval-workspace-deployments.test.ts tests/bridge/eval-subscriptions.test.ts)
(cd MCBE-AI-Agent-addon && pnpm build)
```

离线命令仅为进入实机的准备条件。实机步骤见 [验收清单](prd.md)，不可用模拟环境核销。 受阻项保持未勾选并在原条目注明原因。
