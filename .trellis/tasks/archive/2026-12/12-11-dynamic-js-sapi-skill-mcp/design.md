# 技术设计：SAPI MCP 与动态 JS Skill

## 0. 与现有架构的关系

- 本任务建立在 `12-11-dynamic-js-executor` 之上：`execute_js` / `subscribe_js` / `unsubscribe_js` / `list_js_subscriptions` 与 `AgentDeps.dynamic_js` 已存在。
- 新增两个 pydantic-ai 能力：`MCPToolset`（sapi-docs）与 `pydantic_ai_harness.skills.Skills`（`dynamic-js` Skill）。
- 旧约束“MCP 已删除、不恢复 MCP”（`CLAUDE.md`）改为“仅内置只读 sapi-docs MCP”。这是有意修改契约，不是兼容层。

## 1. 模块划分

| 文件 | 改动 |
|---|---|
| `config/settings.py` | 新增 `McpConfig` / `McpServerConfig` 并挂到 `AgentConfig.mcp`；HTTP/stdio 字段互斥与 URL/超时校验 |
| `config.example.json` | 同步默认 `agent.mcp`（内置 sapi-docs HTTP server） |
| `services/agent/mcp.py` | `build_mcp_toolsets(settings)`：逐个 server 构造 `MCPToolset`；`probe_mcp(toolset, timeout)` 启动探测；失败只跳过该 server |
| `services/agent/skills.py`（可选薄封装） | `build_skills_capability(settings)`：`Skills(directories=[skills_dir], workspace=LocalWorkspaceBackend(repo_root))`；解析失败在启动边界报错 |
| `services/agent/agent_core.py` | `build_agent` 接收 `toolsets` / `capabilities`；把 MCP toolset 与 Skills capability 传给 `Agent` |
| `services/agent/application.py` | 启动时构造 MCP/Skills；MCP 探测失败只警告；保存状态供 `info` 使用 |
| `cli.py` | 启动日志与 `info` 输出 MCP 地址/状态、Skill 目录/名称 |
| `skills/dynamic-js/SKILL.md` | 新增 Skill 正文 |
| `prompts/system.md` | 增补“SAPI 不确定先查 MCP；动态 JS 先加载 Skill” |
| `requirements.txt` | 显式声明 `fastmcp`（`MCPToolset` 依赖）或 pydantic-ai MCP extra |
| `tests/test_mcp_config.py` / `test_skills.py` / `test_mcp_wiring.py` | 见 §6 |

## 2. MCP 接入

```jsonc
{
  "enabled": true,
  "servers": [
    {
      "name": "sapi_docs",
      "transport": "http",
      "enabled": true,
      "url": "https://sapi.dogelake.cn/mcp",
      "timeout_seconds": 10.0
    }
    // 可选 stdio server：
    // {"name": "local_docs", "transport": "stdio", "command": "node",
    //  "args": ["server.js"], "env": {}, "cwd": null, "timeout_seconds": 10.0}
  ]
}
```

```python
from pydantic_ai.mcp import MCPToolset, StdioTransport

# http
toolset = MCPToolset(
    server.url,
    id=server.name,
    init_timeout=server.timeout_seconds,
    read_timeout=server.timeout_seconds,
    tool_error_behavior="failed",
)
# stdio
toolset = MCPToolset(
    StdioTransport(server.command, server.args, env=server.env, cwd=server.cwd),
    id=server.name,
    init_timeout=server.timeout_seconds,
    read_timeout=server.timeout_seconds,
    tool_error_behavior="failed",
)
```

- `MCPToolset` 在每次 run 内按需连接；不需要长期 `async with`。
- **非阻塞边界**：所有 MCP 构造/探测/调用都在 async 路径；启动探测用 `asyncio.wait_for` 之类的有界协程，探测失败不阻塞 `serve`。不写同步 socket/子进程等待，不在 `serve` 启动前做无限期连接。
- 启动探测：优先用 `fastmcp.Client` 或 `await toolset.for_run(ctx)` 做一次有界 `list_tools`；V2 文档说明直接 `list_tools()` 在 run 外可能抛 `UserError`。每个 server 独立探测，失败只跳过该 server。
- 若探测成功，缓存工具名列表用于 `info` 与冲突检查；不缓存工具结果。
- 关闭 `agent.mcp.enabled` 或单个 server 时不构造对应 `MCPToolset`。
- stdio 的 `command` 必须非空、`args` 为字符串列表；启动前不执行命令，探测时才 spawn；stdio 子进程的启动/退出由 `MCPToolset`/FastMCP client 管理，不手写 `subprocess.wait`。
- **降级**：运行期连接失败或工具错误由 `MCPToolset` 的 `tool_error_behavior` 转成模型可见的工具错误；不把 MCP 异常抛到 `RunOutcome` 终态，不重试有副作用的调用。

**降级边界**：MCP 是只读查询能力，不是聊天主链路。探测失败或运行期连接失败不能让 `AI 你好` 失败；运行期 MCP 工具错误由 `tool_error_behavior="failed"` 交给模型，模型可以改用本地 guard/经验继续。

## 3. Skills 接入

```python
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.skills import Skills

skills = Skills(
    directories=["skills"],
    workspace=LocalWorkspaceBackend(Path.cwd()),
    missing_directories="skip",
    duplicate_names="keep_first",
)
```

- `Skills` 在每次 run 开始时读取 `skills/dynamic-js/SKILL.md`；workspace 默认 operator 权限下，模型通过 `load_capability` 按需加载正文（`list_skills` / `load_skill` 只出现在降低权限的 skill 上）。
- Skill 目录随仓库发布；`SKILL.md` 使用 frontmatter：`name: dynamic-js`、`description`、`when_to_use`。
- 解析失败（缺 `description`、YAML 非法）时启动失败并指出文件；`missing_directories="skip"` 只用于可选目录，内置 `skills/` 缺失应视为配置错误。
- 不把 Skill 正文拼进 `prompts/system.md`；系统提示只写“何时加载”。

## 4. 工具名冲突

- MCP 工具名可能被 `MCPToolset` 加前缀（`toolset_id`）。启动后枚举 MCP 工具名，与 `TOOL_REGISTRY` 的本地工具名比较；冲突时启动失败并指出名称。
- 若 pydantic-ai 已经处理前缀/命名空间，则记录实际名字，避免重复检查造成误报。

## 5. Skill 内容结构

`skills/dynamic-js/SKILL.md`：

1. 前置条件：管理员、`agent.dynamic_js.enabled=true`、`execute_js` 工具可见。
2. 工作流：先 `resolve_versions(gameVersion)` → `search_docs` / `get_symbol` / `get_examples` → 写代码 → `execute_js` → 需要持续行为时 `subscribe_js`。
3. 硬约束：guards 禁用项、`ctx.repeat` / `ctx.after`、结果/日志/帧上限、`UNKNOWN` 不重试。
4. 多玩家：写世界前说明影响；工作区文件按玩家文件夹隔离，共享上层放根目录；结构由模型设计。
5. 示例（全部通过共享 guards）：
   - 读取当前玩家位置与维度。
   - 在玩家脚下生成一只实体（`dimension.spawnEntity`）。
   - 在玩家视线方块位置放置方块（`dimension.getBlock` / `setType`）。
   - 订阅 `world.afterEvents.playerSpawn`，向新玩家发送欢迎消息。
   - 可选：长按钻石的订阅骨架（使用 `playerInteractWithBlockAfterEvent` / 物品检查；若 API 名不确定必须先查 MCP）。

## 6. 测试

- `tests/test_mcp_config.py`：默认值、非法 URL/超时、`enabled=false` 不构造。
- `tests/test_skills.py`：解析 `skills/dynamic-js/SKILL.md`；`Skills.load` 能列出 `dynamic-js`；示例代码逐条通过 `check_code`（共享夹具同一规则）。
- `tests/test_mcp_wiring.py`：用假的 MCPToolset/client 断言 `build_agent` 收到 toolset；关闭时不传；探测失败时 Host 仍能构造 Agent。
- `tests/test_cli_info.py`：`info` 输出 MCP 状态与 Skill 名称。
- 离线测试不得发起真实网络请求；真实 MCP 只在冒烟脚本/手工步骤。

## 7. 失败与回滚

- MCP 探测失败：跳过 toolset，聊天照常；`info` 显示不可用。
- Skill 解析失败：启动失败并指出 `SKILL.md` 路径（内置资源损坏属于部署错误）。
- 回滚：`agent.mcp.enabled=false` 关闭 MCP；移除 `skills/` 目录或 `Skills` capability 即回到无 Skill；不影响执行器。
