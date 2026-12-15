# 动态 JS 工作区文件工具与世界级写锁

## Goal

让模型在服务器侧的工作区里读取、创建、修改、检索文件，为多文件动态 JS/TS 工作流提供基础。
文件能力直接复用 `pydantic_ai_harness.file_system.FileSystem`，不自造文件工具；多玩家隔离
**不做 harness 级兜底**，而是在提示词层约定按玩家目录组织，具体结构由模型设计。

本子任务只交付文件工具与世界级写锁；esbuild 编译与导出属于后续子任务。

## 已确认约束

- 工作区是**世界级单根目录**：`agent.workspace.root_dir`（默认 `data/workspaces/default`）。
  所有玩家共享同一个根，靠目录约定隔离，不按玩家切 root。
- 文件工具来自 Harness `FileSystem`（`read_file` / `write_file` / `edit_file` /
  `list_directory` / `search_files` / `find_files` / `create_directory` / `file_info`），
  路径边界、只读模式、体积上限用它的内置实现。
- 仅管理员可用；非管理员看不到文件工具。
- 世界级单写锁：同一时间只有一个玩家能写；读不阻塞；断线或租约到期自动释放。
- 不联网、不安装新依赖。

## Requirements

### R1 配置

- `agent.workspace`（Pydantic，`extra="forbid"`）：
  - `enabled` 默认 `false`；
  - `root_dir` 默认 `data/workspaces/default`；
  - `lock_lease_seconds` 默认 `300`；
  - `max_read_lines` / `max_read_chars` / `max_list_results` / `max_search_results`
    透传给 `FileSystem`，默认沿用 Harness 值。
- `config.example.json`、`python cli.py info` 同步；关闭时零文件工具、零目录创建。

### R2 文件工具

- `FileSystem(root_dir=..., ...)` 作为 capability 接入 `build_agent`。
- 每次 run 通过 `workspace=LocalWorkspaceBackend(root)` 挂载同一个世界级根目录。
- 启动时创建根目录（`storage` 风格：父目录存在即可，失败让 `serve` 退出）。
- 非管理员：文件工具被过滤掉；模型调用不到。管理员 = `dev_mode` 或 `auth.admins`
  （沿用 `is_admin`）。
- `agent.workspace.enabled=false` 时不构造 capability、不挂 workspace、不出现工具。

### R3 世界级写锁

- 工具：`workspace_lock` / `workspace_unlock` / `workspace_status`。
- `workspace_lock`：无持有人时获取，返回 `{ok, holder, expires_at}`；已由自己持有时幂等；
  被他人持有时返回 `{ok:false, holder, expires_at}`，不阻塞等待。
- 写类文件工具（`write_file` / `edit_file` / `create_directory`）在未持有写锁时返回
  `ToolFailed`，提示先 `workspace_lock`；读类工具不受限。
- `workspace_unlock`：持有人或管理员可释放。
- 断线 / 玩家离开：释放该玩家持有的锁。
- 租约：超过 `lock_lease_seconds` 未续期自动失效；`workspace_lock` 可续期。
- 锁状态按世界（进程）共享，不写盘；重启即清空。

### R4 提示词与多玩家

- `prompts/system.md` 增加工作区约定：
  - 多玩家时按玩家目录组织（例如 `players/<name>/`），共享资源才放根目录；
  - 目录结构由模型按任务设计；
  - 写文件前先获取写锁，写完释放；
  - 不要把密钥、令牌写入工作区。
- 不把整份目录树塞进系统提示；模型用 `list_directory` / `find_files` 按需查看。

### R5 测试

- 离线 pytest：配置默认值/非法值、开关关闭不注册、管理员过滤、锁获取/占用/重复/过期/
  释放、写工具未持锁被拒、断线释放、路径逃逸被 Harness 拒绝。
- 不请求真实 LLM、不写真实 `data/`（用 `tmp_path`）。

## Acceptance Criteria

- [ ] `agent.workspace.enabled=false` 时无文件工具、无 workspace 注入。
- [ ] 开启后管理员可见 8 个 Harness 文件工具，非管理员不可见。
- [ ] 未持锁调用写工具返回结构化失败，读工具正常。
- [ ] 锁被他人持有时不阻塞、返回持有人；租约到期后可被获取。
- [ ] 断线释放锁；管理员可强制释放。
- [ ] 提示词包含多玩家目录约定；`config.example.json` / `info` / 测试三处一致。

## Non-goals

- esbuild/TS 编译、导出 addon（后续子任务）。
- 按玩家切分 harness 根目录（明确由提示词约定隔离）。
- 文件版本管理、冲突合并、回收站。
- Shell / 命令执行能力。
