# 执行批次与检查入口

批准后从最新 `origin/dev` 建 `fix/script-runtime` 隔离工作树，携带本任务树和同主题测试，目标 `dev`。当前本地 dev 的独立 README/NOTICE 提交不属于此次修复。开始前核对最新分支、工作树、SDK 公共 wheel 和 Addon 源、已有用户改动；按子任务逐项执行 `task.py start`。父项拥有最后的工具口径、导出和跨层验收。

- [ ] 1｜A Addon 实例、事件订阅与任务资源管理已实现；Addon protocol check、236 项测试、TS build 与 lint 通过。A-AC1–4 未完成验证：候选提交/跨部署存储竞态、完整原生 job/旧代异步错误矩阵和授权实机证据仍缺（细项见 [A 清单](../12-13-script-ownership/prd.md)）。
- [ ] 2｜B Host 真实 TS/SAPI 检查、工作区快照映射及 CI 离线准备已实现；35 前三版 TS2551、第四版生命周期 fallback、26 原码通过及声明负例已验证。B-AC1–5 仍缺完整入口/别名遮蔽矩阵、干净无全局 Node 部署及远端 CI（细项见 [B 清单](../12-13-script-preflight/implement.md)）。
- [ ] 3｜C Host 通知/精确补查、实例关联、一次性模型注入和审计界面已实现；C-AC1–3 留空待 Addon→Host 重绑、历史地图和请求状态矩阵补验（细项见 [C 清单](../12-13-script-feedback/implement.md)）。
- [ ] 4｜两份 Skill 已更新预检、受管生命周期、触发/首拍/效果区分、状态查询与错误恢复指引。离线批次 `tests/test_skills.py tests/test_script_feedback.py tests/test_long_run_replay.py tests/test_script_preflight.py`：52 passed；AC10 保留未勾，待扩充全部状态/旧代/未知回执回放并获得实机证据。
- [x] 5｜`tests/test_script_replay.py` 与 `tests/fixtures/script_runtime/` 固定脱敏会话 26（T7→T8→T9）和 35（v1→v2→v3→v4→修正版）；真实 TS checker 验证 35 的旧版诊断，Addon 回放覆盖等待事件、失败/反馈、修正、同 ID 替换与停止。dev 执行 `npm run mcaddon`，保留独立 `dist/debug/main.js.map` 供 VS Code 调试；归档内 mcpack 不含 map，入口无 map 引用。runtime 导出及 dev 归档入口均在隔离 Node 中加载和运行两局，只提供 `@minecraft/server`，无 Host/mock/SDK 依赖。`pytest tests/test_script_replay.py tests/test_export_dev.py tests/test_export_runtime.py tests/test_export_compiler.py`：22 passed；`ruff check tests/test_script_replay.py` 通过。
- [ ] 6｜获授权独立世界实测（AC12，尚未进行）。记录引擎版本、Addon/Host 候选、当前玩家、世界代号和测试资源位置。隔离测试部署：等 200 tick，非目标动作、目标动作、球位两次、结束重开、受控延迟异常、下一次模型请求、同 ID 更新、显式停用、世界持久部署重载和删除。检查其他玩家同 ID 仍工作。只清自己建立的测试资源。缺设备、权限或事件未触发则逐条注明，保持未勾选。

## 检查

子项先跑相邻测试，父项对最终集成候选补跨层与既有 CI 检查，复用同一候选有效证据：

```bash
python3 .trellis/scripts/task.py validate .trellis/tasks/12-13-script-runtime
python -m pytest -q
(cd MCBE-AI-Agent-addon && pnpm protocol:check && pnpm test && pnpm build && pnpm lint)
```

最终复核：`python -m pytest -q` 为 838 passed；`python -m ruff check config services tools tests cli.py`、`git diff --check`、SDK wheel contract 与 Trellis context validate 通过。Addon 使用已安装 node_modules 直接运行 `node scripts/check-sdk.mjs && node_modules/.bin/vitest run && node_modules/.bin/just-scripts build && node_modules/.bin/just-scripts lint`：236 tests、build、lint 通过。正常 `pnpm` 脚本被 pnpm 在无 TTY 环境试图清理 symlink node_modules 时拒绝；未删依赖，等价本地命令已验证。完整验收差距见各子任务 PRD；AC12 实机未做，任务保持 in_progress。
