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

## 验证结果（2026-12-11）

### 离线

- `.venv/bin/python -m pytest -q` → **636 passed**（MCP/Skill/工作区全部合入 dev 后）。
- `MCBE-AI-Agent-addon` → `vitest run` **192 passed / 18 files**；生产构建 `main.js` 174439 B。
- `python cli.py info`：`sapi_docs` 探测就绪（11 个工具），`Skills: dynamic-js（按需加载）`，
  `动态 JS 执行 / 工作区` 均显示未启用及上限。

### 真实 API key（主机侧 R4）

脚本：`/tmp/smoke_mcp.py`（不入库），真实 provider `main`（DeepSeek `deepseek-v4-flash`，
OpenAI 兼容协议），MCP 开启、Skills 接入、动态 JS 工具关闭。

- MCP 握手成功：`sapi_docs` ready，11 个工具。
- 模型实际调用：`search_docs` ×2、`get_symbol` ×1、`load_capability` ×1。
- 结果：`World.getAllPlayers` 签名确认无参、返回 `Player[]`；Skill 正文加载成功，
  模型正确复述禁用语法（`import`/`export`/`eval`/`Function`/`while`/`do`/C 风格 `for`）
  与 `ctx.repeat` ≤256、`ctx.after` 替代方式。
- 判定：`{"mcp_called": true, "skill_called": true}`。

### 设备侧：NOT VERIFIED（设备版本低于基线）

- 设备 MCBE **1.21.132.1**（Android 8 / SDK 26），仓库基线是 **1.26.30**
  （`@minecraft/server 2.8.0`、`server-ui 2.1.0`，SDK `manifest.test.ts` 锁定）。
- 内容日志实证：`failed to create context` → `requested invalid version [2.8.0] of
  [@minecraft/server]`（可用 2.4.0 / 2.5.0-beta）与 `[2.1.0] of [@minecraft/server-ui]`
  （可用 2.0.0 / 2.1.0-beta）→ `run failed, no runtime or context available`。
  脚本上下文从未创建，`startAddon` / `initializeToolPlayer` 不会执行。
- 临时对齐到 `2.5.0-beta` / `2.1.0-beta` 不可行：该版本的 `server-ui` 缺 DDUI
  （`CustomForm` / `Observable*` / `DataDrivenScreenClosedReason`，5 个 TS2305 编译错误），
  重写 UI 层不属于本任务范围。
- 设备无法升级：`Minecraft 1.26.60.4` APK 要求 Android 9（SDK 29），设备是 Android 8。
- 因此 `execute_js` / 订阅 / 取消的设备侧冒烟**未实机验证**；步骤见
  `docs/dev/dynamic-js-probe.md`，换 ≥1.26.30 设备后按此执行。
