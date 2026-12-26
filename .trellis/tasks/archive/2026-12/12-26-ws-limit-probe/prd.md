# 区分 MCBE 原生命令与 WS 包长上限

本机 1.26.71.1 的 tellraw 在 427 B 成功、428 B 掉线。通过独立改变完整 commandLine 和 WS JSON 的 UTF-8 长度，判断边界是否来自外层包长以及其他命令是否同样受限。

## 验收标准

- [x] 测试工具能逐字节生成原生 tellraw 和 scriptevent，固定 JSON 大小，按 requestId 确认并报告，失败即停；离线测试通过。
- [x] 在隔离世界固定命令、改变外层 JSON，并固定 JSON 对照 427、428 B 的 tellraw。
- [x] 实机检查单帧 scriptevent，区分命令回执、超时和断线。

## 2026-12-26 实机结果

BedrockOnLinux 1.26.71.1，隔离世界，使用 ASCII 正文、不分片。外层 WS JSON 由合法空白补齐；命令长度按解码后完整 `body.commandLine` 的 UTF-8 字节数统计。

| 原生命令 | WS JSON 固定 768 B | WS JSON 固定 1024 B |
|---|---|---|
| tellraw | 426、427 B 成功，428 B 断线 | 400、427 B 成功 |
| scriptevent | 425–427 B 成功，428 B 断线 | 427 B 成功 |

两种命令的边界相同，外层 JSON 更大时 427 B 仍成功。此环境建议保留余量，完整命令预算取 400 B。成功指对应 requestId 收到成功的 commandResponse；未验证 Addon 业务消费，也不能据此推断手机 26.60 的上限。
