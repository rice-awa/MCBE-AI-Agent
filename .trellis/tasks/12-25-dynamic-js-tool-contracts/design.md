# 边界与兼容

- 模型工具注册入口要求 target，Python 直调保留默认值。来源明确直接指定，歧义时问玩家，不跨目标兜底。
- AgentApplication 按当轮 player_name 的管理员判定、工作区绑定和已启用工具确定可读 Skill；模型工具过滤复用当轮结果，不修改跨玩家共享状态。Gateway 仍独立执行鉴权。
- Gateway 在 _publish 前与工作区共享世界 ID 规则 `[A-Za-z0-9_-]{1,128}`。ProgressGuard 在 prepare_workspace 前复用工具的生命周期和权限校验，沿用正常执行的单次编译产物。
- 写进度时区分展示摘要和精确身份。只有无损保留个人调度 ID 时才标记 `exact_schedule="1"`。旧进度无法区分原始 ID 和展示摘要，维持未知，不凭列表自动确认。仍按玩家、轮次、执行 ID、调度 ID、运行状态和成功 tick 匹配。无需数据迁移，回滚只涉及 Host。
