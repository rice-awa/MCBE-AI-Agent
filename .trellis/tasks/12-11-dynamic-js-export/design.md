# 设计：动态 JS 工作区导出（纯使用 / 开发模式）

前置事实（已核对）：仓库无 esbuild / TS 编译链路，父任务的 `dynamic_js.compile` 配置块
从未实现；产品 addon 走 webpack，本机 PATH 无 `esbuild`。本任务自带最小编译步骤，并在
esbuild 缺席时给出确定结论。

## 1. 模块划分

新增 `services/agent/export/` 包（纯 Python 库，不导入 SDK / DTO，不发网络请求）：

| 文件 | 职责 |
|---|---|
| `__init__.py` | 只导出 `WorkspaceExporter`、结果模型与错误码 |
| `models.py` | `ExportMode`（`runtime` / `dev`）、`ExportStatus`、`ExportErrorCode`（StrEnum）、`CompileDiagnostic`、`CompileArtifact`、`ExportOutcome.as_tool_result()`、落盘的 `ExportMeta` |
| `compiler.py` | esbuild 定位、调用、错误解析、产物 hash、workspace 内构建缓存 |
| `templates.py` | 模板目录加载与完整性检查、占位符渲染、`compat.json` 读取、uuid v4 生成 |
| `runtime_pack.py` | 纯使用模式产物组装与 manifest 校验 |
| `dev_project.py` | 开发模式工程组装与字段完整性校验 |
| `service.py` | `WorkspaceExporter`：门禁 → 取锁 → 临时目录构建 → 校验 → 原子改名 → 保留份数清理 → 审计 |
| `audit.py` | 往 `agent.dynamic_js.audit_file` 追加一行 `kind: "export"` |

接入点（现有文件）：

- `services/agent/tools/export.py`：唯一工具 `export_workspace(mode="runtime", name="", description="")`，工具名等于函数名；`name` / `description` 只写入 manifest 展示字段。
- `services/agent/tools/manager.py`：注册表追加一行；`EXPORT_TOOL_NAMES` 受 `agent.workspace.export.enabled` 控制强制禁用。
- `services/agent/tools/deps.py`：`AgentDeps.export_service: WorkspaceExporter | None = None`（fail closed）。
- `services/agent/application.py` / `cli.py`：构造 exporter，启动前 `ensure_output_root()`，`info` 打印状态。
- `config/settings.py`：新增 `ExportConfig`；`config.example.json` 同步。

导出是 Host 侧本地文件业务，不进 `services/agent/contracts.py`，也不产生 `host.*` 协议请求。

## 2. 配置键（`agent.workspace.export`）

```json
{
  "enabled": false,
  "template_dir": "config/templates/addon",
  "output_dir": "data/exports",
  "server_id": "default",
  "entry": "src/main.ts",
  "esbuild_path": "esbuild",
  "compile_timeout_seconds": 30,
  "max_export_bytes": 8388608,
  "keep_exports": 5,
  "include_pack_icon": true,
  "script_eval": false,
  "pack_name_prefix": "mcbe-ai-export"
}
```

语义：

- `enabled` 默认 `false`；关闭时 `export_workspace` 强制禁用（优先于 `enabled_tools`），
  不构造 exporter，不建 `output_dir`，模板目录也不校验。系统提示词不写导出说明，模型
  只从工具描述得知；关闭后工具描述随工具一起消失。
- `enabled=true` 且 `agent.workspace.enabled=false` → 启动失败。导出输入就是工作区根目录，
  没有输入时不能静默变成一个永远失败的开关。
- `template_dir` 存在且含 `runtime/`、`dev/`，否则启动失败（部署资产，与 `guards_file` 同口径）。
- `output_dir` 在启动时 `mkdir(parents=True, exist_ok=True)`，失败让 `serve` 在监听前退出。
- `server_id` 只用于目录分层（默认 `default`），本期不做多世界并发。
- `entry` 是工作区内的相对路径；绝对路径或 `..` 越界在导出时记 `INVALID_PARAMS`。
- `esbuild_path`：不含路径分隔符时按 PATH 查找，含分隔符时按文件路径校验；启动不校验。
- `max_export_bytes` 卡的是产物 payload 目录的字节总和（不含 `export_meta.json`）。
- `keep_exports`：成功后只清理 `<output_dir>/<server_id>/` 下匹配
  `^\d{8}-\d{6}-[0-9a-f]{4}$` 的目录，按名称保留最新 N 份；其他文件一律不动。
- `include_pack_icon`：产物里是否带 `pack_icon.png`（模板里的副本，来源于产品 addon 的
  `pack_icon.png`，一次性拷入仓库）。
- `script_eval`：为 `true` 时 runtime manifest 根节点才带 `capabilities: ["script_eval"]`。
- `pack_name_prefix` 与导出 id 组成包名，如 `mcbe-ai-export-20261211-153012-a1b2`。

## 3. 编译步骤

输入：`<workspace_root>/<entry>` 为 esm TypeScript 入口。命令固定为：

```
<esbuild> <entry> --bundle --format=esm --platform=neutral --target=es2022
          --external:@minecraft/* --outfile=<tmp>/main.js --log-level=warning --color=false
```

- 通过 `asyncio.create_subprocess_exec` 直接执行，不经 shell；`compile_timeout_seconds` 超时
  杀进程记 `COMPILE_TIMEOUT`。stdin 不接、stdout/stderr 各截断 8 KiB 进入诊断。
- 工作区先做 import 扫描（`.ts` 全文正则取 `from "..."` / `import "..."`）：
  非相对路径且不以 `@minecraft/` 开头 → `THIRD_PARTY_IMPORT`，不调 esbuild。
- 错误解析：优先读 esbuild 的 JSON 日志（追加 `--log-level` 不行时降级为 stderr 文本正则），
  统一成 `CompileDiagnostic{file, line, column, message}`，最多 20 条；文件路径裁成相对
  工作区路径。`COMPILE_FAILED` 总是携带 `diagnostics`。
- hash：产物字节的 sha256 前 16 位十六进制，记 `compile_hash`。
- 缓存：`<workspace_root>/build/<hash>/main.js` + `meta.json`（entry、hash、bytes、ts）。
  同一 hash 已存在时跳过 esbuild 调用，直接复用；同一工作区的 `runtime` / `dev` 导出
  复用这份缓存。运行时 `eval_execute` 直接执行 JS，不读取该缓存，因此这里只承诺
  "导出复用缓存"，不承诺"运行时与导出共用编译产物"。

### esbuild 缺失的降级判断

每次导出开始时判定（不缓存跨次结果，装好 esbuild 后下一次即可用）：

1. `esbuild_path` 含路径分隔符 → 必须存在、是文件、可执行；否则视为缺失。
2. 否则 `shutil.which(esbuild_path)`；返回 `None` 即缺失。

缺失后的分支固定：

- `runtime`：返回 `ESBUILD_MISSING`（消息给出安装提示），**不创建任何产物目录**。
  没有编译产物就没有可加载的包，这里不做"直接拷 TS"的半成品。
- `dev`：导出继续，`export_meta.json` 写 `"compile": {"status": "unavailable", "hash": null}`，
  工具结果 `warnings` 明确写出"host 未安装 esbuild，未做编译校验"。理由：开发模式的目的
  就是在另一台机器上本地构建，host 工具链缺席不该阻断交付源码。

两种都不是静默降级：runtime 明确失败，dev 明确写进 meta 和工具结果。

## 4. 产物目录

公共结构：`<output_dir>/<server_id>/<yyyymmdd-hhmmss>-<4hex>/`，先写
`<export_dir>/.tmp` 再整体 rename 成 `payload/`。`export_meta.json` 与 payload 平级：

```json
{"export_id":"...","mode":"runtime","pack_name":"...","uuid":"...","compile_hash":"...",
 "compile":{"status":"ok","bytes":1234},"file_count":3,"bytes":1300,
 "source":{"entry":"src/main.ts","workspace":"data/workspaces/default"},
 "created_at":"...","player":"..."}
```


纯使用模式：

```
<export_dir>/export_meta.json
<export_dir>/payload/
├── behavior_packs/<pack>/
│   ├── manifest.json      # format_version 2，uuid 每次新 v4，version [1,0,0]
│   ├── pack_icon.png      # include_pack_icon=true 时
│   └── scripts/main.js    # 与 build/<hash>/main.js 字节相同
└── resource_packs/<pack>/ # resources 模块 + pack_icon.png
    └── manifest.json
```

两种模式都产出 BP+RP 双包，`dependencies` 互指：行为包列 `@minecraft/*` 模块与资源包
header uuid，资源包只列行为包 header uuid。`validate_linked_packs` 在落盘前校验双向
uuid/版本一致。这样把 BP 或 RP 任一导入世界，另一个会一起生效。

manifest 由模板 `runtime/behavior_packs/manifest.json.tmpl` 与 `runtime/resource_packs/manifest.json.tmpl` 渲染：`{{UUID}}`（header 与 script module 各一个
独立 v4）、`{{PACK_NAME}}`、`{{PACK_TITLE}}`、`{{PACK_DESCRIPTION}}`、`{{VERSION}}`、
`{{MIN_ENGINE}}`、`{{MODULE_NAME}}`、`{{DEPENDENCIES}}`。`{{PACK_NAME}}` 继续用于目录与
模块名；`{{PACK_TITLE}}` / `{{PACK_DESCRIPTION}}` 来自工具传入的 `name` / `description`
（规范化后写入 header，留空用包名与默认描述）。`min_engine_version` 始终来自
`config/templates/addon/compat.json`；`@minecraft/*` 版本优先取工作区 `package.json`
（去掉 `^` / `~` / `>=` 前缀），再由 `node_modules/<module>/package.json` 覆盖，缺失时
回落到 `compat.json`。`tests/test_export_config.py` 既有 `compat.json` 自洽断言，也有与产品 addon
manifest 的引擎基线对齐断言。`dependencies` 只列 bundle 里实际出现的 `@minecraft/*`（`@minecraft/server`
恒有）。`capabilities` 仅在 `script_eval=true` 时存在。

开发模式：

```
<export_dir>/export_meta.json
<export_dir>/payload/mcbe-ai-export-<id>-dev/
├── package.json            # esbuild 脚本 + devDependencies（esbuild、typescript）
├── tsconfig.json
├── esbuild.config.mjs      # 与 host 相同的 bundle/external 参数
├── scripts/                # 工作区 src/**/*.ts 原样拷贝，主入口 scripts/main.ts
├── behavior_packs/<pack>/  # manifest.json（依赖 RP）+ pack_icon.png
└── resource_packs/<pack>/  # manifest.json（依赖 BP）+ pack_icon.png
```

不引入 `just-scripts`：生成工程要能离线安装后 `pnpm build` 直接出包，单一 esbuild 工具链
比再多一个构建框架更短。`package.json` 的 `scripts.build` 调 `node esbuild.config.mjs`，
输出仍写回 `behavior_packs/<pack>/scripts/main.js`；BP/RP manifest 同样互指依赖。

## 5. 错误码与失败语义

`ExportStatus`：`exported` / `failed` / `rejected` / `disabled`。
`ExportErrorCode`（放结果的 `reason`，与父任务 `reason` 习惯一致）：

| 码 | 触发 | 是否留目录 |
|---|---|---|
| `DISABLED` | 服务未注入 / 开关关闭 | 否 |
| `NOT_ADMIN` | 非管理员（工具与服务各查一次） | 否 |
| `INVALID_PARAMS` | mode 非法、entry 越界、entry 不存在 | 否 |
| `BUSY` | 工作区写锁由他人持有 | 否 |
| `ESBUILD_MISSING` | runtime 模式下找不到 esbuild | 否 |
| `THIRD_PARTY_IMPORT` | 引用了 `@minecraft/*` 以外依赖 | 否 |
| `COMPILE_FAILED` | esbuild 非零退出，带 diagnostics | 否 |
| `COMPILE_TIMEOUT` | 超过 `compile_timeout_seconds` | 否 |
| `TEMPLATE_INCOMPLETE` | 模板缺文件 / 占位符残留 | 否 |
| `MANIFEST_INVALID` | 渲染结果字段缺失、uuid 非法 | 否 |
| `DEST_EXISTS` | 目标 `<export_id>` 已存在 | 保留原目录 |
| `SIZE_EXCEEDED` | payload 超过 `max_export_bytes` | 否 |
| `DISK_FULL` | `OSError` 且 `errno == ENOSPC` | 否 |
| `IO_ERROR` | 其他文件系统错误 | 否 |

统一语义：除 `DEST_EXISTS` 外任何失败都删除 `.tmp`，最终目录只有在完整构建并校验通过后
才通过一次 rename 出现；失败不写 `export_meta.json`。`export_id` 冲突时重新生成一次
（最多 3 次）仍冲突才返回 `DEST_EXISTS`。`SIZE_EXCEEDED` 时若本次是新编译，删除刚写入的
`build/<compile_hash>/`；命中既有缓存则保留。审计写入失败只记 warning，不改变结果。
关闭 `agent.workspace.export.enabled` 时工具强制禁用，且不出现在系统提示词的未启用工具
说明里（`info` / 审计仍能看到）；其他禁用工具照旧列出。

导出全程持有工作区写锁（已有则由本人续期，否则尝试获取）：拿到的是同一时刻的一致快照。
锁不可用时立即 `BUSY`，不排队等待。

## 6. 测试策略

| 文件 | 覆盖点 |
|---|---|
| `tests/test_export_config.py` | 默认值、`extra="forbid"`、`enabled` 需 workspace 开启、模板目录校验、`config.example.json` 字段一致、`info` 输出 |
| `tests/test_export_compiler.py` | 假 esbuild 脚本；参数正确、超时、错误 JSON 解析、hash 稳定性、缓存复用、import 扫描 |
| `tests/test_export_esbuild_missing.py` | PATH 与显式路径两种判定；runtime → `ESBUILD_MISSING` 且无目录；dev → 带 warning 成功 |
| `tests/test_export_runtime.py` | 目录与 manifest 字段、uuid v4 每次不同、entry 存在、`script_eval` 开关、与 `build/<hash>/main.js` 字节相等 |
| `tests/test_export_dev.py` | `package.json` scripts / devDependencies、`tsconfig.json` 字段、源码拷贝完整、双包骨架 |
| `tests/test_export_failures.py` | `DEST_EXISTS`、`SIZE_EXCEEDED`、ENOSPC monkeypatch、`TEMPLATE_INCOMPLETE`、失败后无残留 |
| `tests/test_export_tools.py` | 注册/强制禁用、非管理员拒绝且 exporter 零调用、审计一行不含源码、锁占用 `BUSY` |
| `tests/test_export_offline.py` | monkeypatch `socket.socket` 抛错，runtime 与 dev 全流程通过 |

夹具：`tests/fixtures/export/fake_esbuild`（可执行 Python 脚本，写产物 / 输出错误 JSON /
sleep 触发超时）、`tests/fixtures/export/workspace/`。全部用假 esbuild，不依赖真实
TypeScript 工具链；真实 esbuild 与实机加载标注"未验证"。