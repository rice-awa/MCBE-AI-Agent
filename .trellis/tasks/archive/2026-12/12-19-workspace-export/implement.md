# 工作区写锁、构建与导出：执行与验证

**前置**：无。先修复依赖识别、租约和产物保留，再统一编译流程。T09 的性能基线在改动前采集。

从实施时最新 dev 对照审查基线，已修复的反例以现有测试和提交作证。以下命令在仓库根目录执行。

## T01 · 导出使用真实依赖，防止旧包和残缺源码

- [x] 用临时工程和真实 esbuild 对照两次 main.js、双包 manifest、dev 文件和构建输出。
- [x] 统一源码分类，替换正则判定并将缓存命中改为可证明的新鲜输入；覆盖增删与更名。
- [x] 对照无 esbuild、第三方依赖、切换入口和超限失败；更新导出指南可支持范围。

```bash
.venv/bin/python -m pytest -q tests/test_export_compiler.py tests/test_export_runtime.py tests/test_export_dev.py tests/test_export_offline.py tests/test_workspace_execution.py
```

## T05 · 严格校验写入租约并覆盖导出全程

- [x] 可控时钟配合编译屏障覆盖同名请求及租约换代。
- [x] 统一文件写和导出授权，修正状态与解锁提示；复用续期和最终释放逻辑。
- [x] 核对借用、自动获取、无权限和读路径，记录目录及锁最终状态。

```bash
.venv/bin/python -m pytest -q tests/test_workspace_lock.py tests/test_workspace_tools.py tests/test_export_failures.py tests/test_export_tools.py
```

## T06 · 保护本次导出并按真实顺序清理历史

- [x] 用临时目录和固定 ID 复现两个连续导出的路径变化。
- [x] 调整保留算法与当前目录保护，覆盖同秒多次及跨秒顺序。
- [x] 核验返回路径、双包内容、保留数量和异常告警。

```bash
.venv/bin/python -m pytest -q tests/test_export_runtime.py tests/test_export_failures.py tests/test_export_dev.py
```

## T09 · 统一版本与编译器，收回取消进程并测量快照成本

- [x] 先采集基线，锁定版本、禁用编译器和取消反例。
- [x] 合并编译器选择与回收逻辑，单独提取版本，调整快照 IO 及清理顺序。
- [x] 复测相同工程；核对缓存失效、离线导出、锁丢失与模板版本，保留对照表。

```bash
.venv/bin/python -m pytest -q tests/test_workspace_snapshot.py tests/test_workspace_execution.py tests/test_export_compiler.py tests/test_export_offline.py tests/test_export_runtime.py tests/test_export_dev.py tests/test_export_failures.py
```

## 验收记录

在本目录 evidence.md 按编号逐条记录提交、夹具、修复前后观测及命令结果。仅通过既有测试不能代替新反例。受阻项保持未勾选并注明原因。
