# 技术设计：工作区文件工具与世界级写锁

## 0. 与现有架构的关系

- 建立在 `12-11-dynamic-js-executor` 之上：执行器负责“跑代码”，工作区负责“放代码”。
- 文件能力完全来自 `pydantic_ai_harness.file_system.FileSystem`；本任务只做配置、管理员门禁、
  世界级锁与提示词，不复制文件 API。
- 多玩家隔离是**提示词约定**，不是 harness 沙箱；与用户明确要求一致。

## 1. 模块划分

| 文件 | 改动 |
|---|---|
| `config/settings.py` | `WorkspaceConfig` 挂到 `AgentConfig.workspace`；路径与上限校验 |
| `config.example.json` | 同步默认 `agent.workspace` |
| `services/agent/workspace.py` | `build_workspace(settings)`：构造 `FileSystem`、根目录、`LocalWorkspaceBackend`；`LockedFileSystemToolset` |
| `services/agent/workspace_lock.py` | `WorkspaceLock`：持有人、过期时间、获取/续期/释放/查询 |
| `services/agent/tools/workspace.py` | `workspace_lock` / `workspace_unlock` / `workspace_status` 三个工具 |
| `services/agent/tools/deps.py` | `is_admin: bool`、`workspace_lock: WorkspaceLock | None` |
| `services/agent/tools/manager.py` | 注册三个锁工具；`workspace.enabled=false` 时强制禁用 |
| `services/agent/agent_core.py` | `build_agent` 接收 `capabilities`（已支持）；`run_agent` 透传 `workspace=` |
| `services/agent/application.py` | 启动构造工作区；run 时挂载 backend；断线释放锁 |
| `services/gateway/session_store.py` / `hook.py` | 断线/玩家离开回调释放锁 |
| `prompts/system.md` | 多玩家目录约定与写锁流程 |
| `cli.py` | `info` 显示工作区根目录、开关、锁租约 |

## 2. 配置

```jsonc
"workspace": {
  "enabled": false,
  "root_dir": "data/workspaces/default",
  "lock_lease_seconds": 300,
  "max_read_lines": 2000,
  "max_read_chars": 50000,
  "max_list_results": 1000,
  "max_search_results": 1000
}
```

- `root_dir` 必须是绝对路径或相对仓库根目录；启动时 `mkdir(parents=True, exist_ok=True)`。
- 配置校验只做形状与正数；目录创建在 `AgentApplication.start()`，失败让 `serve` 退出。

## 3. 文件能力接入

```python
from pydantic_ai_harness.file_system import FileSystem
from pydantic_ai.workspaces import LocalWorkspaceBackend

filesystem = FileSystem(root_dir=root, read_only=False, tools=DEFAULT_TOOL_NAMES)
```

- `FileSystem` 是 capability：`build_agent(..., capabilities=[skills, filesystem])`。
- 每次 `run_agent` 传 `workspace=LocalWorkspaceBackend(root)`；同一个根目录。
- Harness 自己处理路径规范化、越界拒绝、只读模式、读取上限。
- 非管理员过滤：用 `FilteredToolset(filesystem.get_toolset(), predicate)` 包一层，
  predicate 读 `ctx.deps.is_admin`。`AgentDeps.is_admin` 在 run 组装时由
  `services/gateway/auth.py` 的 `is_admin(settings, player_name)` 计算。
- 写锁门禁：`LockedFileSystemToolset(WrapperToolset)` 在 `call_tool` 前检查
  `tool.name in {"write_file","edit_file","create_directory"}`，要求
  `ctx.deps.workspace_lock.held_by(player_name)`，否则 `ToolFailed`。

## 4. 写锁

```python
@dataclass
class WorkspaceLock:
    lease_seconds: float
    _holder: str | None
    _expires_at: float | None  # monotonic

    def acquire(player, *, now) -> LockResult
    def release(player, *, force=False, is_admin=False) -> bool
    def status(now) -> LockStatus
    def held_by(player, now) -> bool
```

- 单一进程内锁，`asyncio.Lock` 保护状态；不写盘，重启清空。
- 获取：无人持有或已过期 → 成功并续期；自己持有 → 续期；他人持有 → 失败返回持有人。
- 释放：持有人或管理员（`force`）可释放。
- 断线：`AgentApplication.cancel_player` / gateway 的 `playerLeave` 清理路径调用
  `lock.release(player, force=True)`。
- `workspace_status` 返回 `{held, holder, expires_in}`；管理员可看到全部。
- 锁工具本身也只在管理员可用（与文件工具同一过滤）。

## 5. 工具注册与开关

- 三个锁工具在 `TOOL_REGISTRY` 注册；`agent.workspace.enabled=false` 时强制并入 disabled
  （与动态 JS 相同的安全开关语义）。
- 文件工具来自 capability，不经过 `ToolManager`；关闭时直接不构造 capability。
- `enabled_tools` 显式列出 `workspace_lock` 但 workspace 关闭时，仍强制禁用并 warning。

## 6. 提示词

`prompts/system.md` 工作区段落：

- 多玩家时按玩家目录组织（`players/<name>/`），共享资源才放根目录；结构由模型设计。
- 写文件前 `workspace_lock`，完成或放弃时 `workspace_unlock`；读不需要锁。
- 不写密钥、令牌、`.env`；Harness 也会拒绝只读匹配。
- 大目录先 `list_directory` / `find_files`，不要假设文件存在。

## 7. 测试

- `tests/test_workspace_config.py`：默认值、非法上限、路径空白、示例配置一致。
- `tests/test_workspace_lock.py`：获取/占用/幂等续期/过期/强制释放/断线释放。
- `tests/test_workspace_tools.py`：关闭时不注册；管理员过滤；未持锁写被拒；读放行。
- Harness 路径逃逸用临时根目录断言（`../` 被拒）。
- `info` 输出测试用 fake runtime。

## 8. 失败与回滚

- 根目录创建失败：`serve` 在监听前退出，指出路径。
- 锁工具异常：返回结构化 `ToolFailed`，不拖垮本轮。
- 回滚：`agent.workspace.enabled=false` 即关闭；不删除已有文件。
