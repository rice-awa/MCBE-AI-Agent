# 复用与单一契约

## 先搜索再新增

在根目录优先使用 `rg` 搜索已有实现、常量、错误 code 和测试：

```bash
rg -n "player_name|SubmitResult|RunOutcome|SnapshotGateway|mcbews:|host\." core services tests MCBE-AI-Agent-addon
```

先回答：职责是否已经属于 `core/session.py`、`HostSessionStore`、`AgentApplication`、
`services/gateway/delivery.py`、SDK delivery 或 Addon 的 `bridge/hostClient.ts`？
若是，扩展现有 API 并沿用相邻测试；不要复制出第二份会话键、分片器或响应格式。

## 本项目的高风险重复

- **玩家身份提取**：不要在多个命令中各自从事件猜玩家；入口提取 `sender` 后通过
  `player_name` 显式传递。
- **长文本 / 流式交付**：Python 侧复用 `services/gateway/delivery.py` 与 SDK
  `McbeOutboundDelivery`；Addon 侧复用 `bridge/hostSync.ts` 维护的单一 `host.events`
  订阅，不要每个 panel 自己开流。
- **结果契约**：`SubmitResult`、`SessionResult`、`RunOutcome`、`PlayerSnapshotOutcome`
  已集中在 `services/agent/events.py` 与 `contracts.py`；不要在调用点重新定义状态字符串。
- **Provider 构造**：所有 Model / Provider 都从 `services/agent/providers.py` 的
  `ModelRegistry` 显式构造；不要在命令或测试里拼 `vendor:model` 字符串。
- **脱敏**：日志统一使用 `config/redaction.py` 的 helper，不要手写一套"看起来差不多"的
  截断。
- **Addon 协议入口**：产品代码只从 `scripts/bridge/sdk.ts` 引用 SDK 导出；不要在新文件
  里重复声明 `mcbews:*` 字符串、编解码或分片逻辑。

## 何时抽象

当同一规则被两个以上跨层消费者读取，或重复逻辑会改变安全/并发/协议语义时，应在拥有数据
的边界创建共享类型、decoder、normalizer 或 projection。只使用一次的简单转换不必为了形式
抽象成公共模块；抽象必须让调用方更难绕过真实契约。

### 已验证的反重复模式：单一终态对象

当"执行"与"收尾"之间需要稳定返回值时，提取为共享 dataclass，让调用方基于结果而非内部
实现分支：

- `run_agent` 只返回 `RunOutcome`；`AgentApplication` 根据它发 `RunCompleted` /
  `RunFailed`、保存历史或丢弃过期结果。
- 收益：运行内部不直接决定 UI 事件或持久化；测试面向 `RunOutcome` 的稳定接口验证行为，
  不依赖内部状态。

错误示例——绕过契约直接依赖内部实现：

```python
# 在收尾处读取运行内部变量
if agent._last_text:  # ❌ 依赖内部状态
    emit_done()
```

正确示例——通过 `RunOutcome` 分发：

```python
outcome = await run_agent(...)
if outcome.success:
    await emit(RunCompleted(...))
else:
    await emit(RunFailed(code=outcome.error_code or "LLM_ERROR"))
```

## 提交前复查

- 搜索是否存在同名/同义实现和旧协议字符串（`MCBEWS/1`、`mcbeai:`、`mcbews:text_resp`）。
- 搜索新增字段的所有消费者，确认没有遗漏 `player_name`、`conversation_id`、
  `response_id` 或错误 code。
- 对相似批量修改再次运行 `rg`，并补上统一 helper 的测试，而不是只确认编译通过。
