# 实施清单

## 0. 分支与基线

- [ ] 从 `feature/dynamic-js-executor` 的已提交基线分出 `feature/dynamic-js-sapi-skill-mcp`
- [ ] 复用主仓库 `.venv` 与 `MCBE-AI-Agent-addon/node_modules`（符号链接，不重装）

## 1. 配置与依赖

- [ ] `config/settings.py`：`McpConfig`（`enabled`、`servers`）与 `McpServerConfig`（`name`、`transport`、`enabled`、`url`、`command`、`args`、`env`、`cwd`、`timeout_seconds`），挂到 `AgentConfig`
- [ ] HTTP/stdio 字段互斥：http 必须有 `url`、不得有 `command`；stdio 必须有 `command`、不得有 `url`
- [ ] `name` 唯一、非空；`timeout_seconds` > 0；HTTP URL 必须 `https://`（本地调试可放宽到 `http://` + 文档说明）
- [ ] `config.example.json` 同步（内置 sapi-docs HTTP server）
- [ ] `requirements.txt` 显式声明 `fastmcp`（或 pydantic-ai MCP extra）
- [ ] 测试：默认值、非法值、HTTP/stdio 互斥、关闭开关

## 2. MCP

- [ ] `services/agent/mcp.py`：逐个 server 构造 `MCPToolset`（HTTP URL / `StdioTransport`）、启动探测、失败降级
- [ ] `services/agent/agent_core.py`：`build_agent` 接收 `toolsets` / `capabilities`
- [ ] `services/agent/application.py`：启动时构造并逐个探测；保存每个 server 的状态
- [ ] 工具名冲突检查（多个 server 的 `name` 唯一；工具名与本地工具冲突时报错）
- [ ] `cli.py info` 输出每个 server 的 name/transport/状态/工具名
- [ ] 测试：关闭不构造；单个 server 探测失败仍能启动；stdio 构造参数正确；冲突报错

## 3. Skill

- [ ] 新建 `skills/dynamic-js/SKILL.md`（frontmatter + 注意事项 + ≥4 个示例）
- [ ] `services/agent/skills.py` 或 `agent_core.py`：`Skills(directories=["skills"], workspace=LocalWorkspaceBackend(root))`
- [ ] `prompts/system.md`：SAPI 不确定先查 MCP；动态 JS 先加载 Skill
- [ ] 测试：解析、目录、示例逐条过 guards

## 4. 真实冒烟

- [ ] 启动 Host（真实 provider key，`agent.mcp.enabled=true`，`agent.dynamic_js.enabled=true`，`dev_mode`）
- [ ] 设备进入世界并发起对话：查 SAPI → `execute_js` 返回无害值
- [ ] 证据：MCP 工具调用、审计 `execute` 行、聊天回复、JSONL
- [ ] MCP 不可达时标 `NOT VERIFIED`

## 5. 文档与收尾

- [ ] `CLAUDE.md`：MCP 边界、`agent.mcp`、Skill 位置、工具清单
- [ ] `docs/mcbe-dynamic-js-eval.md`：R4 改为 MCP + Skill
- [ ] `.trellis/spec/backend/`：配置/工具/错误章节
- [ ] `python cli.py info`、`config.example.json`、测试三处一致
- [ ] 全量离线测试：`.venv/bin/python -m pytest`、`vitest run`

## 验证命令

```bash
cd /home/riceawa/Desktop/code/MCBE-AI-Agent/.claude/worktrees/dynamic-js
.venv/bin/python -m pytest tests/test_mcp_config.py tests/test_skills.py tests/test_mcp_wiring.py -q
.venv/bin/python cli.py info
cd MCBE-AI-Agent-addon && ./node_modules/.bin/vitest run
```

## Review gates

1. 关闭 MCP 时零网络、零工具；打开且不可达时聊天不受影响。
2. Skill 示例全部通过共享 guards；`info` 能看到 Skill。
3. 真实冒烟有 MCP 调用证据，不是只跑离线测试。
4. 文档中的旧“不恢复 MCP”约束已更新。
