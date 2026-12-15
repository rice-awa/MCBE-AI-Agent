# 故障排查

[返回快速开始](../README.md#快速开始) · [配置参考](configuration.md)

## 无法启动

从包含 `cli.py` 的源码根目录运行。若提示 `audit_file parent directory does not exist`，
创建 `data/`（或你自定义的审计目录）。即使动态 JS 关闭，启动时也检查该目录和 Addon 内的规则文件。

## 游戏无法连接

检查行为包、资源包和 Beta API 是否都已启用，服务端与 Addon 是否来自同一个版本。
跨设备时使用电脑的局域网 IP，确认防火墙允许来自可信局域网的连接。

```bash
ss -tulpn | grep 8080          # Linux：确认端口在监听
python cli.py info             # 确认 host/port 与 provider 配置
```

先用 `python cli.py info` 确认 WebSocket 传输模式。默认 WS 用 `/wsserver <IP>:8080`，
游戏侧需启用 WebSocket 并关闭“需要加密的 WebSocket”。启用
[WSS](configuration.md#启用游戏连接-wss) 后改用 `/wsserver wss://<域名>:8080`，
并检查设备是否信任证书、连接主机名是否与证书匹配。若 TLS 已连通但游戏仍要求加密会话，
检查游戏的“需要加密的 WebSocket”设置；它涉及独立的 `enableencryption` 机制。

## 模型请求失败

```bash
python cli.py test-provider main
tail -f logs/app.log
```

## 配置加载失败

错误信息会指出缺失的 JSON 路径或环境变量名。常见原因：

- `config.json` 仍是旧版扁平 provider 格式 → 按[配置参考](configuration.md) 改写为 `providers` 实例。
- `${VAR}` 引用的变量没有在 `.env` 或进程环境中设置。provider 的 `api_key` 缺值只警告、
  不阻塞启动；`auth` 等位置的 `${VAR}` 缺值仍会让启动失败。
- provider 实例列在 `python cli.py info` 里但带「缺少 API Key」→ 在 `.env` 填好对应变量
  后重启；不填则切到该实例会失败。

## 内存或并发过高

可在已有节点下调低每位玩家的排队数和 WebSocket 消息队列长度：

```json
{
  "agent": { "max_pending_per_player": 2 },
  "websocket": { "max_queue": 16 }
}
```


## 工作区看不到之前的源码

工作区按存档的世界 UUID 放在 `agent.workspace.root_dir/<world_id>/`（默认
`data/workspaces/<world_id>/`）。世界 UUID 由 Addon 写入存档动态属性
`mcbe_agent:world_id`，之后每次连接只读复用。排查时先分清三类记录：

- **部署记录**（`list_js_deployments`）：存放在世界动态属性 `mcbeai:eval_deployments_v1`，
  只说明脚本部署过，不返回源码，也不代表源码在工作区目录里。
- **世界 ID**（`workspace_status` 的 `world_id`）：对应当前连接解析出的存档 UUID 和
  `data/workspaces/<world_id>/` 目录；同一存档重进后应保持不变。
- **本地源码目录**：工作区里的 `src/` 文件，只有通过工作区文件工具写入的源码才会出现在这里。

排查步骤：

1. 看 Host 日志的 `world_identity_resolved`（带 `connection_id`、`world_id`、`source`：
   `existing` 复用 / `created` 首次创建），确认同一存档是否复用了同一个 UUID。
2. 若出现 `world_identity_unavailable`，看 `stage`：`not_ready`（世界未就绪）、
   `read_failed`、`invalid_value`（存档值不是合法 UUIDv4，不会被覆盖）、`write_failed`、
   `readback_mismatch`（写入后回读不一致）、`request_failed`（桥接请求失败）。失败时
   Host 不缓存身份、不回退到 `default`，下一轮会重新解析；普通聊天不受影响。
3. 若出现 `world_identity_invalid`，说明 Addon 返回的 ID 未通过 Host 校验；日志不会记录
   非法原值。
4. 身份解析成功后，`workspace_bound` / `workspace_bind_failed` 记录实际绑定结果。绑定失败
   时本轮隐藏工作区工具，文件不会写到其他世界目录。
