# 世界身份的持久化边界

## 先定位身份在哪一步变化

现有链路：Addon `scripts/bridge/capabilities/worldIdentity.ts` 从世界动态属性
`mcbe_agent:world_id` 取值 → MCBEWS/2 `get_world_identity` →
`services/gateway/agent_gateway.py` 校验 → `services/agent/application.py` 按连接缓存 →
`WorkspaceManager.bind` 绑定 `<root_dir>/<world_id>/`。断线只清运行时缓存和锁。

在同一测试存档记录行为包 header UUID、包版本、属性首次读取结果、返回的 UUID 和 Host 实际绑定。对照仅重连、保存重进和 Host 重启，固定工作区根目录。优先区分：

- 重进时属性已缺失：核查读写时机、存档是否真正保存、实际加载的行为包身份是否一致。仓库的 2.7 → 2.8 升版没有改 header UUID，不代表现场加载的一定是该包。
- 属性仍在：逐段比对返回值、网关校验、缓存和目录选择，修正首次出现偏差的环节。

## 身份契约

| 状态 | 处理 |
| --- | --- |
| 已有合法 UUIDv4 | 只读复用，保留现有键及目录结构。 |
| 世界已就绪，确认属性不存在 | 由 Addon 初始化 UUIDv4；读、写、回读之间不异步让出，严格相等才返回成功。 |
| 世界未就绪、读取异常、值非法、写入异常或回读不一致 | 返回 WORLD_ID_UNAVAILABLE，保留原值供排查；Host 不缓存失败，下轮重试。 |

回读只检验当前写入。若重载后属性仍丢失，必须解决导致丢失的原因再验收。若存档内身份被彻底清除，单凭缺失无法区分新旧世界；不按玩家名、世界名、种子或最近访问时间猜测历史归属。

## 兼容、诊断与回退

- 保留现有成功结果的 ok、world_id 和失败结果的 reason；在现有能力内补充创建、读取或失败阶段，Host 关联 connection_id、校验后的 world_id 及绑定结果。不要记录非法属性原值。
- 工作区和进度继续共用一次身份解析；不改变按玩家认证、会话、写锁释放和权限边界。身份失败时不回退到 default。
- 不修改 SDK、不重写历史目录或已有动态属性。实机用备份或专用测试存档；回退使用原版本 Host 和同一 header UUID 的行为包，保留数据。
