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
