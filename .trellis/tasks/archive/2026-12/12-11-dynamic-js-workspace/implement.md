# 实施清单

## 0. 分支与基线

- [ ] 从 `feature/dynamic-js-executor` 已提交基线分出 `feature/dynamic-js-workspace`
- [ ] 复用主仓库 `.venv` 与 `node_modules`（符号链接，不重装）

## 1. 配置

- [ ] `config/settings.py`：`WorkspaceConfig`（enabled / root_dir / lock_lease_seconds /
      max_read_lines / max_read_chars / max_list_results / max_search_results）
- [ ] 挂到 `AgentConfig.workspace`，默认关闭
- [ ] `config.example.json` 同步
- [ ] `tests/test_workspace_config.py`

## 2. 工作区构造

- [ ] `services/agent/workspace.py`：`WorkspaceRuntime`（root、backend、capability、toolset）
- [ ] 根目录创建与错误信息
- [ ] `build_workspace(settings)`；关闭时返回 `None` 且不建目录
- [ ] `FilteredToolset` 管理员过滤（`ctx.deps.is_admin`）
- [ ] `LockedFileSystemToolset` 写工具门禁

## 3. 写锁

- [ ] `services/agent/workspace_lock.py`：acquire / renew / release / status / held_by
- [ ] `services/agent/tools/workspace.py`：三个工具
- [ ] `AgentDeps` 增加 `is_admin`、`workspace_lock`
- [ ] `ToolManager` 注册与 `workspace.enabled=false` 强制禁用
- [ ] 断线/玩家离开释放

## 4. 接入

- [ ] `application.py` 启动构造；`run_agent` 传 `workspace=`
- [ ] `build_agent` capabilities 追加 `FileSystem`
- [ ] `cli.py info` 显示工作区状态
- [ ] `prompts/system.md` 多玩家目录约定与写锁流程

## 5. 测试与文档

- [ ] `tests/test_workspace_lock.py`
- [ ] `tests/test_workspace_tools.py`（含路径逃逸）
- [ ] `CLAUDE.md`、`.trellis/spec/backend/` 同步
- [ ] 全量 `pytest`

## 验证命令

```bash
cd /home/riceawa/Desktop/code/MCBE-AI-Agent/.claude/worktrees/dynamic-js
.venv/bin/python -m pytest tests/test_workspace_config.py tests/test_workspace_lock.py tests/test_workspace_tools.py -q
.venv/bin/python -m pytest -q
.venv/bin/python cli.py info
```

## Review gates

1. 关闭时无文件工具、无目录创建、无 workspace 注入。
2. 非管理员看不到任何工作区工具。
3. 未持锁写被拒、读放行；租约与断线释放正确。
4. 路径逃逸由 Harness 拒绝，不自造第二套路径校验。
5. 提示词明确“多玩家按目录约定隔离，结构由模型设计”。
