# 设计：审计状态判定、read_skill、MCP 前缀、轨迹归位

## 边界

| 层 | 改动 | 不碰 |
|---|---|---|
| 工具契约 | 结果统一以 `ok` 表达成败（已存在，只是审计不认） | `DynamicCodeStatus` 取值、`step.tool_finished.outcome` |
| Agent 装配 | `read_skill` 走 `TOOL_REGISTRY`；`Skills` 只做启动期解析 | 工作区 `FileSystem`、MCP 降级、Skill 解析失败语义 |
| MCP 适配 | `PrefixedToolset(prefix="mcp")` | `DegradableToolset` 降级行为、探测超时 |
| 审计后端 | `tool_status`、sub 归位与汇总 | 数据库 schema、SSE 帧形状 |
| 审计前端 | sub 行嵌套渲染、`mcp` 通道标签 | 时间轴投影算法、Inspector 标签页结构 |

## D1 工具成败：`ok` 是唯一权威

```python
def tool_status(span_status: Any, result: Any) -> Any:
    if isinstance(result, dict):
        ok = result.get("ok")
        if isinstance(ok, bool):          # bool 必须先判，True 也是 int
            return "OK" if ok else "ERROR"
        status = result.get("status")     # 旧形状 / 无 ok 的结果：保持原判据
        if isinstance(status, str) and status and status != "ok":
            return "ERROR"
    return span_status
```

理由：所有本地工具结果都由 `as_tool_result()` 或手写 dict 显式给出 `ok`（`contracts.py:70/93/195`、
`wiki.py:113/188`、`workspace.py`），`status` 是工具自定义状态字（`executed` / `rejected` /
`unavailable`），不是成功判据。MCP 工具返回文本，没有 `ok`，继续走 span 状态。

不改 `DynamicCodeStatus`：`executed` 同时用于执行、订阅、列表三种操作，语义由 `value_type` /
`data` 区分；把 `ok` 立为权威后它不需要再兼职表达成败。

## D2 `read_skill`：把 Skills 降级为解析器

### 为什么不能改名

- `load_capability` 是 pydantic-ai 保留工具名（`LOAD_CAPABILITY_TOOL_NAME`），只要存在任何
  `defer_loading=True` 的 capability 就由框架注入，且名字写进 `LoadCapabilityCallPart.tool_name`
  的 `Literal`，历史解析依赖它。
- harness `Skills` 的 `_Skill.__init__` 硬编码 `defer_loading = True`，没有开关。

结论：要模型看到 `read_skill`，就不能把 `Skills` 作为 capability 挂载。

### 结构

```text
启动期（AgentApplication.start）
  build_skills()            # 仍用 harness 解析 SKILL.md（frontmatter、duplicate、missing）
  load_skill_catalog()      # 失败即部署错误，保持现有 fail-fast
    ├─ self._skill_bodies = {name: skill.render()}          → AgentDeps.skills
    └─ 技能目录文本（name + description + when_to_use）        → 追加进 self._instructions
运行期
  read_skill(ctx, name) → {"ok": true, "status": "loaded", "name": ..., "instructions": ...}
                        → 未知名字 {"ok": false, "reason": "UNKNOWN_SKILL", "available": [...]}
```

- `AgentDeps.skills: Mapping[str, str]`（名称 → 已渲染正文）。存字符串而不是 `SkillDefinition`，
  避免 harness 类型渗进 `tools/deps.py`，也让工具无 I/O。
- 系统提示：`__init__` 保留 `self._base_instructions`（文件文本 + 未启用工具说明）；
  `start()` 里 `self._instructions = base + "\n\n" + 技能目录段`。上下文预算读的就是
  `self._instructions`（`application.py:486/785/837`），与 Agent 构造同源，符合现有约束。
- 技能正文不常驻提示，目录只给一行描述。

### 接受的代价

正文从「system 语音注入（`InstructionDeltaPart`）」变成「工具输出」。pydantic-ai 文档明确说
工具输出里的指令更容易被后续用户话术或工具结果推翻。dynamic-js 是编码指南而非安全策略，
风险可接受；`read_skill` 的结果文案里会强调「以下是 dynamic-js Skill 的约束，按其执行」。

### 备选（已否决）

- 保留 `Skills` + 额外注册 `read_skill`：模型同时看到两个加载入口，更乱。
- monkey-patch `LOAD_CAPABILITY_TOOL_NAME`：历史 part 的 `Literal` 与框架文案仍写 `load_capability`，
  且属于改库内部实现，升级即碎。

## D3 MCP 前缀

`services/agent/mcp.py`：

```python
MCP_TOOL_PREFIX = "mcp"

@dataclass
class McpToolset(PrefixedToolset[Any]):   # 保住 server 名，MCP telemetry 依赖 toolset.id
    server_id: str
    @property
    def id(self) -> str | None:
        return self.server_id

# start_mcp 内
runtime.toolsets.append(McpToolset(DegradableToolset(toolset), prefix=MCP_TOOL_PREFIX, server_id=server.name))
```

- 探测仍在原始名字上做（`probe_mcp_server` 拿到 `search_docs`）；`McpServerStatus.tool_names`
  存**前缀后**的名字，因为 `cli.py info` 与日志要反映模型实际看到的名字。
- 冲突检查：同一 server 内重复、两个 server 之间重复仍报 `McpToolNameConflict`；与本地工具的
  冲突检查改成比对 `mcp_<name>`，前缀让这类冲突结构上不可能，检查保留为防御。
- `_FRAMEWORK_TOOL_NAMES` 删除：不再有 deferred capability，框架不再注入 `load_capability`；
  `read_skill` 本身在 `TOOL_REGISTRY` 里，已由 `local_tool_names` 覆盖。
- `tool_channel()`：`name.startswith("mcp_")` → `"mcp"`。前端 `ToolChannel` 加 `"mcp"`，
  `CHANNEL_LABEL` 加「MCP」。

## D4 轨迹归位

### 后端（`tools/audit/trajectory.py`）

1. 现有祖先解析不变（sub → 最近 `execute_tool` / `chat` 祖先）。
2. 解析结果为空时，按时间包含归属：若 sub 的 `[t0, t1]` 落在某个 `execute_tool` span 的
   `[start, end]` 内（容差 20ms），`parent_span_id` 设为该 span。依据是实测数据里 MCP 的
   `POST` 与对应 `tools/call` 窗口重合，而 fastmcp 没有建立父子 span 关系。
3. 仍为空（MCP 会话握手 / `tools/list` / 运行期准备）：**不再逐条成行**，按 `(turn, host)` 合成
   一条 `sub` 步骤：
   - `tool`: `"MCP 会话"`（http host 作为 `args.host`）
   - `args`: `{"host": ..., "requests": N}`
   - `t0`: 组内最早开始；`t1`: 组内最晚结束（有未结束项则 `None`）
   - `status`: 组内最坏（任一 error → error；任一 running → running；否则 ok）
   - `span_id` / `parent_span_id`: `None`；`key` 用 `setup:<host>`
   单条请求的明细仍在 `/api/requests/{id}/spans`，不入账本。

步骤 id 方案新增：`${request_id}:sub:setup:${host}`。前端按 id 合并增量，必须稳定。

### 前端（`tools/audit/web`）

- `Ledger.tsx`：从 `turn.steps` 里按 `parent_span_id` 建 `childrenByParent`；父行（tool/model）
  渲染后渲染其子行，缩进 + 默认折叠，父行右侧显示 `N 个子调用` 徽标（可点开）。
- 折叠状态存 `expandedChildIds: Set<parentStepId>`，与现有 `expandedThinkIds` 同构。
- 过滤 / 搜索：保持现有行为（命中即平铺显示），不因为嵌套把命中行藏起来。
- `LedgerRow`：新增 `childCount` / `childrenOpen` / `onToggleChildren`；`audit-row--sub` 已有样式，
  加缩进类。
- `subLabel`：父行已表明工具时只显示 `POST`，去掉重复的 host。

## 兼容与回滚

- 无配置变更、无存储迁移；审计是读时计算，旧会话重开即按新规则显示。
- 回滚点：D1（一行函数）、D2（工具 + 装配 + 提示词）、D3（MCP 包装）、D4（轨迹 + 前端）互相独立，
  可分别回退。
- 风险：D3 之后模型看到的工具名变化，旧 JSONL 历史里的 `tool_call.name` 仍是旧名，审计按名字
  原样展示，不做重写。
