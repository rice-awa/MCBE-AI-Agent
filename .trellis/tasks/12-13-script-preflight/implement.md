# B 执行计划

- [ ] B1｜**部分完成**：已用[类型实验](../12-13-script-runtime/research/typecheck.md)锁定 TS 5.9.3 与 SAPI 2.8.0/2.1.0，加入声明生成/校验、真实语义样本、CI 准备和 npm 缓存离线恢复；未验证清洁源码归档交付、无全局 Node 的安装及所有不可用恢复路径。
- [ ] B2｜**部分完成**：已实现虚拟 CompilerHost、工作区/动态 JS 检查、诊断偏移与生命周期规则；真实 26/35 样本覆盖部分正负例，并加入跨 asyncio loop 重建回归。完整四种入口、别名/遮蔽与抑制指令矩阵、冷启动及连续 20 次热请求/峰值内存、进程失效/取消/两玩家隔离尚未全部验证。
- [ ] B3｜**部分完成**：已接入 `WorkspaceRuntime`、`prepare_workspace`、`ProgressGuard`、`workspace_status`，并生成 Host 外置 source map；拒绝不发送及快照执行目标化测试通过。Gateway 动态 JS 接线与地图按执行实例关联/迟报隔离仍待 C 集成后联验。
- [ ] B4｜**未完成**：已在无 node_modules 的临时源码目录用 npm 缓存完成启动自动安装，清空 PATH 后复用私有 Node 并验证 TS2345；完整源码发行包和独立目标机尚未实测；CI 的干净环境准备步骤尚未由远端工作流实际执行。恢复：联网同平台运行 `python services/agent/preflight/prepare.py`，离线目标机复制同平台 `services/agent/preflight/node_modules`；已有 npm 缓存可运行 `python services/agent/preflight/prepare.py --offline`。

```bash
python -m pytest tests/test_workspace_execution.py tests/test_workspace_snapshot.py tests/test_workspace_tools.py tests/test_dynamic_js_gateway.py tests/test_dynamic_js_guards.py tests/test_dynamic_js_tools.py tests/test_progress.py tests/test_export_compiler.py
```

新增真实编译器集成用例与上述命令一起跑；CI 不得用 mock 或 `skip` 代替版本化语义负例。运行前核对 A 的 ctx 类型和 C 的关联字段，消费方只读映射接口。


进度（2026-12-13）：独立复验者报告组合 54 项测试通过；本任务另已顺序运行 `tests/test_script_preflight.py` → `tests/test_workspace_execution.py::test_real_snapshot_through_both_guards`，以及反向顺序，均各 4 项通过（含跨 loop 回归）。目标化修复还通过 `tests/test_progress.py::test_not_sent_and_file_update_without_forced_reread`。上述测试不替代 B4 的真实部署验证或 B3 的 C 联验；B1–B4 状态见各项说明，未完成项继续保持未勾选。
