# 实施步骤：动态 JS 工作区导出

执行顺序按依赖排列。标 **[可并行]** 的步骤与其他并行项无共享文件，可同时做；其余按序。
统一验证前缀：`PY=.venv/bin/python`（本机 `python3` 无依赖）。每步结束跑
`$PY -m pytest tests/test_export_*.py -q` 里已存在的文件，最后一步跑全量。

## 0. 前置检查（只读）

确认基线没漂移：`$PY cli.py info`、`$PY -m pytest -q` 全绿；`git status --short` 无
未预期改动。产出：无修改。

## 1. 配置模型

改 `config/settings.py`：

- 新增 `ExportConfig`（`extra="forbid"`，字段与默认值按 design §2）。
- `WorkspaceConfig` 加 `export: ExportConfig = Field(default_factory=ExportConfig)`。
- 校验：`export.enabled=true` 时要求 `enabled=true`（工作区）且 `template_dir` 是目录并
  含 `runtime/`、`dev/`；路径字段拒绝空白；整数范围 `ge=1`，`compile_timeout_seconds>0`。

新文件 `tests/test_export_config.py`：默认值、形状、四条失败路径、少字段报错。

验证：

```bash
$PY -m pytest tests/test_export_config.py -q
$PY -c "from config.settings import Settings; print(Settings().agent.workspace.export.enabled)"
```

## 2. 示例配置与 CLI 展示 **[可并行，与 3]**

改 `config.example.json`（`agent.workspace.export` 全字段）、`cli.py`（`info` 打印
启用状态 / 模板目录 / 产物目录 / esbuild 路径 / 保留份数）。

验证：`$PY cli.py info | grep -A6 '工作区'`；`python3 -m json.tool config.example.json`。

## 3. 结果模型与错误码 **[可并行，与 2]**

新文件 `services/agent/export/models.py` + `__init__.py`：`ExportMode`、`ExportStatus`、
`ExportErrorCode`、`CompileDiagnostic`、`CompileArtifact`、`ExportMeta`、
`ExportOutcome.as_tool_result()`（`ok/status/reason/message/mode/export_dir/file_count/
bytes/compile_hash/warnings`）。

验证：`$PY -c "from services.agent.export import ExportOutcome, ExportErrorCode"`。

## 4. 模板资产（依赖 1 的目录约定）

新增：

```
config/templates/addon/compat.json
config/templates/addon/runtime/behavior_packs/manifest.json.tmpl
config/templates/addon/runtime/resource_packs/manifest.json.tmpl
config/templates/addon/runtime/pack_icon.png          # 从产品 addon 复制
config/templates/addon/dev/package.json.tmpl
config/templates/addon/dev/tsconfig.json
config/templates/addon/dev/esbuild.config.mjs
config/templates/addon/dev/behavior_packs/manifest.json.tmpl
config/templates/addon/dev/resource_packs/manifest.json.tmpl
config/templates/addon/dev/pack_icon.png
```

`compat.json`：`min_engine_version`、`minecraft_modules`（`@minecraft/server` 等兜底版本）。
导出时另读工作区 `package.json` 的 `@minecraft/*` 版本（去 `^` / `~` / `>=` 前缀），再用
`node_modules/<module>/package.json` 覆盖；`min_engine_version` 仍只用 `compat.json`。
新文件 `services/agent/export/templates.py`：目录完整性检查、`{{NAME}}` 渲染（渲染后残留
`{{` 即 `TEMPLATE_INCOMPLETE`）、`compat.json` 读取、工作区版本解析、uuid4。

验证：

```bash
$PY -c "from pathlib import Path; from services.agent.export.templates import load_templates; load_templates(Path('config/templates/addon'))"
```

## 5. 编译器

新文件 `services/agent/export/compiler.py`，按 design §3：

- `find_esbuild(path) -> str | None`
- `scan_imports(root, files) -> list[str]`（`THIRD_PARTY_IMPORT`）
- `async compile(root, entry, config) -> CompileArtifact`（进程、超时、诊断、hash）
- `cached_artifact(root, hash)` / `build/<hash>/` 写入

夹具 `tests/fixtures/export/fake_esbuild` + `fake_esbuild_slow`（`chmod +x`，首行
`#!/usr/bin/env python3`），`tests/fixtures/export/workspace/src/{main,util}.ts`。

新文件 `tests/test_export_compiler.py`、`tests/test_export_esbuild_missing.py`。

验证：

```bash
$PY -m pytest tests/test_export_compiler.py tests/test_export_esbuild_missing.py -q
```

## 6. 纯使用模式组装

新文件 `services/agent/export/runtime_pack.py`：BP+RP 双包组装与 manifest 校验
（`format_version`、四个独立 uuid、script 模块 `entry` 存在、`min_engine_version` 为三元数组、
依赖去重、`validate_linked_packs` 校验 BP↔RP 互指）、`scripts/main.js` 字节写入、
`pack_icon.png` 可选；`display_name` / `description` 写入两侧 header，`versions` 覆盖模块版本。

新文件 `tests/test_export_runtime.py`。

验证：`$PY -m pytest tests/test_export_runtime.py -q`。

## 7. 开发模式组装 **[可并行，与 6]**

新文件 `services/agent/export/dev_project.py`：源码拷贝（保留相对路径）、入口重命名成
`scripts/main.ts`、双包骨架（复用 `runtime_pack.build_pack_pair`，BP↔RP 互指）、
`package.json` / `tsconfig.json` 字段校验；双包 header 使用 `display_name` / `description`，
`package.json` dependencies 使用 `versions`。

新文件 `tests/test_export_dev.py`。

验证：`$PY -m pytest tests/test_export_dev.py -q`。

## 8. 服务编排与审计（依赖 3、5、6、7）

新文件 `services/agent/export/service.py`（`WorkspaceExporter`：门禁、取锁、`.tmp` 构建、
校验、rename、保留份数清理、`DEST_EXISTS` 重试）与 `services/agent/export/audit.py`
（复用 `agent.dynamic_js.audit_file`，一行 `kind: "export"`，含
`player/connection_id/mode/export_id/ok/reason/files/bytes/compile_hash`）。

新文件 `tests/test_export_failures.py`（`DEST_EXISTS`、`SIZE_EXCEEDED`、ENOSPC monkeypatch、
`MANIFEST_INVALID`、`BUSY`、`TEMPLATE_INCOMPLETE`、失败无残留、新编译缓存在
`SIZE_EXCEEDED` 时被清理而既有缓存保留）、`tests/test_export_offline.py`（`socket.socket` 抛错）。

验证：

```bash
$PY -m pytest tests/test_export_failures.py tests/test_export_offline.py -q
```

## 9. 工具接入（依赖 8）

改 `services/agent/tools/export.py`（新）、`tools/manager.py`、`tools/deps.py`、
`services/agent/application.py`、`cli.py`（构造 + `ensure_output_root`）。

- 工具描述写清两种 mode、输入是当前工作区、`name` / `description` 应先读代码再生成、
  失败时 `status != exported` 不要声称成功。
- 工具层在调用 service 前复查管理员；service 侧仍保留同一门禁与审计。
- `manager.py` 里 `_EXPORT_TOOL_NAMES` 与 `dynamic_js`/`workspace` 同样的强制禁用分支；
  因导出开关关闭而禁用时不出现在提示词的未启用工具说明里。

新文件 `tests/test_export_tools.py`。既有 `tests/test_dynamic_js_tools.py` 的注册表断言
若枚举全部工具，同步更新。

验证：

```bash
$PY -m pytest tests/test_export_tools.py tests/test_dynamic_js_tools.py -q
$PY cli.py info | grep 'export_workspace'
```

## 10. 文档与全量验证（最后）

更新 `CLAUDE.md`（Agent 约束的工具清单 + Configuration 段）、
`.trellis/spec/backend/directory-structure.md`（`services/agent/export/`）、
`prompts/system.md`（仅一句：导出仅在工具可用时使用）。

验证：

```bash
$PY -m pytest -q
$PY cli.py info
python3 -m json.tool config.example.json >/dev/null
```

## 并行图

```
1 ─┬─ 2 ─┐
   ├─ 3 ─┤
   └─ 4 ─┴─ 5 ─┬─ 6 ─┐
                └─ 7 ─┴─ 8 ─ 9 ─ 10
```

2/3 可与 4 同做；6/7 在 5 之后互相独立，可并行。

## 未覆盖（不在本任务）

真实 esbuild 产物、实机加载（缺 ≥1.26.30 设备）、多世界并发、带 npm 依赖的导出。