# 设计：AI 消息广播（全服 / 指定玩家）

需求与验收见 `prd.md`。本文只讲机制、边界、数据流与取舍。

## 1. 结论

在 Gateway 层用 **EventSink 包装器** 组合广播能力：

- `BroadcastPolicy` 持有全局策略（`all` + `players`），负责判定与持久化；
- `BroadcastSink` 包住现有 `TextDelivery`，原样转发所有事件，只在 `RunCompleted` 时
  额外向 `@a` 发两条 tellraw；
- 管理命令 `#广播` 走现有命令树，按 `auth.admins` 鉴权。

Agent、SDK、JSONL、`TextDelivery` 的渲染逻辑都不改。

## 2. 数据流

```text
玩家 A 提交聊天（游戏内命令 或 DDUI host.chat.submit）
      │
      ├─ 构建 per-player TextDelivery（现状，target=A）
      │
      └─ BroadcastPolicy.is_broadcast(A)?
             │ 否 → 只包 TextDelivery
             │ 是 → BroadcastSink(inner=TextDelivery, question, @a sender)
             ▼
      AgentApplication.submit(...) → run → 事件流
             │
             ├─ TextDelta / ThinkingDelta / ToolStatus / Notice / RunFailed
             │        └─ 原样转发给 inner（请求者视角不变）
             │
             └─ RunCompleted（JSONL 已提交）
                      ├─ inner 处理（A 的流式收尾、text.done）
                      └─ 广播：tellraw @a 「A 问：…」 + 「AI 答：…」
```

管理命令：

```text
#广播 ... → HostCommandHandlers.handle_broadcast
              ├─ 已登录？        否 → 请先登录（现有入口已处理）
              ├─ 管理员？        否 → 无权限
              ├─ 解析子命令 → BroadcastPolicy.update(...)
              └─ 持久化成功 → 回执当前状态
```

## 3. 组件

### 新增 `services/gateway/broadcast.py`

```python
BroadcastState      # pydantic：all: bool = False, players: list[str] = []
BroadcastStore      # load(path) / save(path, state)；临时文件 + os.replace
BroadcastPolicy     # 持有 state；is_broadcast(name)；async update(...)
BroadcastSink       # EventSink 包装器：转发 + RunCompleted 时广播
make_broadcast_sender(state, flow, *, log_raw) -> TellrawSender
```

要点：

- `BroadcastPolicy` 用 `asyncio.Lock` 串行化读改写，避免两个管理员同时改状态丢更新。
- 玩家名匹配用 `casefold()`；存储保留输入原文；重复项按 casefold 判重。
- `BroadcastSink` 广播异常全部 `try/except` 吞掉并记日志；绝不向 `AgentApplication`
  抛异常（`_emit` 虽然也兜底，但包装器自己处理更清晰）。
- `BroadcastSink.reset()` 转发给 inner（`getattr(inner, "reset", None)`），兼容
  `12-08-mid-turn-steering` 的残留重排契约。
- `BroadcastSink` 在构造时接收 `question` 与 `player_name`，完成时一次性发送；
  不逐 delta 广播。

### `config/settings.py`

- `AuthConfig.admins: list[str] = []`，validator 去空白、拒绝空项、casefold 去重。
- `StorageConfig.broadcast_file: Path = Path("data/broadcast.json")`。
- `SUPPORTED_COMMAND_TYPES` 增加 `"broadcast"`。
- `_default_command_tree()` 增加：

  ```python
  "broadcast": CommandNode(
      aliases=["#广播", "#broadcast"],
      type="broadcast",
      description="（管理员）管理 AI 消息广播",
      usage="<状态|全服 on|off|玩家 <名字> on|off|列表|重置>",
  )
  ```

### 组装与接入

- `services/gateway/server.py`：构造 `BroadcastStore` + `BroadcastPolicy`，注入
  `HostCommandHandlers` 与 `HostBusiness`（两处构造分别在 `server.py:67`、`:100`）。
- `services/gateway/command_handlers.py`：
  - `handle_command` 增加 `broadcast` 分支；
  - 新增 `handle_broadcast`，解析子命令并调用 `policy.update(...)`；
  - `_build_sink` 在 `TextDelivery` 外按策略包 `BroadcastSink`。
- `services/gateway/business.py`：`_build_sink` 同样包 `BroadcastSink`。
- `cli.py:252 info()`：打印 `auth.admins`、`storage.broadcast_file` 与加载到的状态。

### 广播文本

- 提问：`【AI广播】{player} 问：{question}`，`minecraft.info_color`。
- 回答：`【AI广播】AI 答：{answer}`，`minecraft.agent_color`。
- 文本进入 SDK `chunk_tellraw` 前会经过 `sanitize_tellraw_text`；玩家名与提问不需要
  宿主额外转义，但设计上仍拒绝空玩家名。

## 4. 关键实现点

### 判定时机

广播判定在 **submit 之前**（构建 sink 时）做一次。管理员在轮次进行中改策略，不影响
已在跑的轮次；下一轮生效。这与 `AgentApplication` 的 per-player 串行语义一致。

### 持久化

```python
async def update(self, mutate: Callable[[BroadcastState], BroadcastState]) -> BroadcastState:
    async with self._lock:
        new_state = mutate(self._state.model_copy(deep=True))
        await asyncio.to_thread(self._store.save, self._path, new_state)
        self._state = new_state
        return self._state
```

先写盘再换内存：写盘失败时内存保持旧值，命令回复错误。启动加载失败只告警，默认关闭。

### 命令解析

`#广播` 是单节点、单 `type`，内容在 handler 内解析（与 `handle_conversation` 同一风格）：

```text
"" / "状态"                     → 状态
"全服 on|off|开|关|true|false"  → all
"玩家 <名字> on|off|..."        → players
"列表"                          → 列表
"重置"                          → all=False, players=[]
其他                            → 用法提示
```

玩家名允许包含空格？Bedrock 玩家名不含空格，直接取剩余整段并 `strip()`；为空则报用法。

### 管理员

```python
def is_admin(settings: Settings, player_name: str) -> bool:
    if settings.dev_mode:
        return True
    target = player_name.strip().casefold()
    return any(target == name.casefold() for name in settings.auth.admins)
```

## 5. 取舍

- **包装器而不是改 `TextDelivery`**：广播需要提问文本、策略和 `@a` sender，这些都不属于
  单轮渲染职责；包装器还能保持现有测试与 steering 的 sink 契约不变。
- **完成时广播而不是逐 delta**：避免长回答把出站流量翻倍、避免增量顺序与请求者流交错，
  也符合“@a 全部看见”的验收；代价是其他人看到的是完整回答而不是流式。
- **全局持久化而不是每连接内存**：广播是服务器策略，重连/重启不应重置；放在
  `storage` 下与现有 tokens/conversations 一致。
- **配置名单而不是第二套密码**：不新增 secret 管理；管理员是服务器所有者显式配置的
  玩家名，玩家无法自助提权。
- **不排除请求者**：需求明确 `@a`；`@a[name=!...]` 的 Bedrock 支持未实机验证，列为
  Out of Scope。

## 6. 风险

| 风险 | 处理 |
|------|------|
| 长回答广播使出站流量约翻倍 | 仅在成功完成时发一次；不做流式广播；限流列为后续 |
| 请求者收到重复副本 | 需求接受；排除选择器需实机验证，暂不做 |
| 两个管理员并发改状态丢更新 | `BroadcastPolicy` 用 `asyncio.Lock` |
| 状态文件损坏导致启动失败 | 加载失败回落默认关闭并告警 |
| 写盘失败但内存已改 | 先写盘后换内存；失败回滚并回复错误 |
| 包装器破坏 steering 的 `reset()` 契约 | `BroadcastSink.reset()` 转发 inner |
| `tellraw @a` 依赖 Addon 执行 | 实机 smoke 验证；自动化测试只验证命令构造与调用 |
| 管理员名单拼写错误导致无权限 | 启动只校验非空；`cli.py info` 打印名单便于核对 |
| 广播内容包含敏感提问 | 由管理员显式开启；默认关闭，符合最小暴露原则 |
