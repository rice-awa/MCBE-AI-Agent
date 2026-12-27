# 设计
参考 openai/codex 的 codex-rs/core/src/context/turn_aborted.rs：在模型可见的用户侧上下文标记中断，提示核对副作用。只记录本次运行的事件，不依赖审计，不自动重放。
- [x] 在原玩家锁内收尾，turn 行原子记录 status、code 和消息；旧行默认成功。中断无 assistant 答案，计入列表。
- [x] 保留临时 prev_error，沿用工具脱敏；不改变成功广播、进度权限或 SDK 协议。
