# AI 消息广播：全服 / 指定玩家

## Goal

默认行为保持不变：玩家与 AI 的对话只有请求者自己能看见。新增一套**全局、可在游戏内
修改**的广播策略：

- **全服广播**：开启后，所有已认证玩家的 AI 问答以 `@a` 发给服务器内全部玩家。
- **指定玩家广播**：只广播名单内玩家的 AI 问答。
- 两者互相独立，命中任一条件即广播；默认都关闭。

广播内容为**提问 + 回答**（已与需求方确认），并标注提问者。管理员通过游戏内命令修改
策略，配置持久化，重启后保留。

## Background（已核实事实）

| 事实 | 证据 |
|------|------|
| 每个 Agent run 的输出都汇成 `EventSink` 事件，最终由 `TextDelivery` 渲染成 tellraw | `services/gateway/delivery.py:105`、`:187` |
| tellraw 发送器按连接构建，默认 `target=玩家名`；SDK 的 `send_tellraw` 原生接受 `target="@a"` | `services/gateway/delivery.py:73`；`mcbe-ws-sdk/src/mcbe_ws_sdk/delivery/outbound.py:57` |
| `tellraw @a` 由 Addon 在服务端执行，天然覆盖全服，不需要额外广播通道 | `mcbe-ws-sdk/src/mcbe_ws_sdk/flow/flow_control.py:52`、`protocol/minecraft.py:22` |
| 游戏内聊天与 DDUI 聊天是两条独立入口，各自构建 sink，但都调用同一个 `AgentApplication.submit` | `services/gateway/command_handlers.py:240`、`:501`；`services/gateway/business.py:112`、`:296` |
| 成功轮次在 JSONL 提交后才发 `RunCompleted`，其中带完整回答文本 | `services/agent/application.py:434` |
| sink 异常被 `_emit` 吞掉，不改变运行终态 | `services/agent/application.py:1064` |
| 当前认证只有一个共享登录密码，**没有管理员角色** | `config/settings.py:676` |
| 命令树按 `type` 分发，未知 type 在编译期告警并跳过 | `services/gateway/settings_map.py:70`、`config/settings.py:445` |

## Requirements

### R1 广播状态与持久化

- 全局状态形状：`{"all": bool, "players": [string, ...]}`，默认
  `{"all": false, "players": []}`。
- 判定：`is_broadcast(player) = all or player ∈ players`；玩家名匹配大小写不敏感，
  存储保留管理员输入的大小写。
- 状态落盘到 `storage.broadcast_file`（默认 `data/broadcast.json`），采用临时文件 +
  `os.replace` 原子写入。
- 启动时加载一次：文件缺失或损坏时回落到默认关闭并记 warning，不阻止 `serve` 启动；
  写入失败时命令报错并回滚内存状态。
- 修改立即生效；进行中的轮次沿用 submit 时已做出的广播判定。

### R2 广播内容与投递

- 只在**成功轮次**（`RunCompleted`，且 JSONL 已提交）后广播，向 `@a` 发送两条 tellraw：
  - `【AI广播】<玩家> 问：<原始提问>`，使用 `minecraft.info_color`；
  - `【AI广播】AI 答：<完整回答>`，使用 `minecraft.agent_color`。
- 提问文本是剥离聊天前缀 / `@ai` 提及后真正提交给模型的内容，不包含命令前缀。
- 失败、超时、取消、会话写入失败均不广播；思考、工具状态、流式增量不广播。
- 广播是 best-effort：发送异常只记日志，不影响请求者看到的回答、JSONL 与运行终态。
- 长文本交给 SDK 分片；宿主不手写 `commandLine` 分片。
- 请求者本人也在 `@a` 范围内，会额外收到一份广播副本；这是已知且可接受的重复。

### R3 管理命令

- 命令树新增根节点 `#广播`（别名 `#broadcast`），`type="broadcast"`；
  `SUPPORTED_COMMAND_TYPES` 增加 `broadcast`。带 `#` 前缀避免吞掉正常聊天。
- 语法（子命令在 handler 内解析，不新增多个 command type）：

  | 命令 | 行为 |
  |------|------|
  | `#广播` / `#广播 状态` | 显示全服开关、指定玩家列表 |
  | `#广播 全服 on\|off` | 开关全服广播；接受 `开/关`、`true/false` |
  | `#广播 玩家 <名字> on\|off` | 加入 / 移出指定玩家列表 |
  | `#广播 列表` | 列出指定玩家 |
  | `#广播 重置` | 关闭全服广播并清空列表 |

- 未知子命令、缺参数或非法开关值：回复用法提示，不改变状态。
- 成功修改后回复当前状态；`#广播 玩家 <名字> on` 对已存在玩家保持幂等。
- 非管理员回复“无权限”，状态不变；未登录仍由现有命令入口统一回复“请先登录”。

### R4 管理员认定

- 新增 `auth.admins: list[str]`，默认 `[]`；启动时去首尾空白、拒绝空项、大小写不敏感去重。
- 管理员 = `dev_mode` 或玩家名在 `auth.admins` 中（大小写不敏感）。
- 管理员身份是配置属性，不绑定连接；重连后仍按配置认定。

### R5 接入点

- 游戏内聊天路径（`HostCommandHandlers.handle_chat`）与 DDUI 路径
  （`HostBusiness._handle_chat_submit`）使用同一份广播策略与同一套 sink 包装。
- 广播目标固定 `@a`，复用请求者连接的 SDK delivery；不新增 WebSocket、不新增旁路服务。
- 不修改 `TextDelivery` 的现有渲染逻辑；用 `EventSink` 包装器组合广播。
- 包装器实现 `reset()` 并转发给内层 sink，保持与回合中途 steering 任务的 sink 契约兼容。

### R6 可观测性

- 日志：广播发送记 `broadcast_sent`（mode、player、chars），失败记 `broadcast_failed`；
  状态写入失败记 `broadcast_state_write_failed`。
- `python cli.py info` 打印管理员名单、广播状态文件与当前加载到的状态。
- `帮助` 输出包含 `#广播`。

## Acceptance Criteria

- [ ] 默认配置下，A 与 AI 对话，B 看不到任何广播内容。
- [ ] `#广播 全服 on` 后，A 的提问与回答以 `@a` 广播给所有在线玩家；A 自己的流式输出不受影响。
- [ ] `#广播 全服 off` 且 `#广播 玩家 B on` 后，只有 B 的问答被广播，A 的不广播。
- [ ] 重启 `serve` 后广播状态与名单保持。
- [ ] 非管理员执行 `#广播 ...` 收到“无权限”，状态不变。
- [ ] 未登录执行 `#广播` 收到“请先登录”。
- [ ] 失败 / 取消 / 超时的轮次不产生广播。
- [ ] 广播发送失败不影响请求者的回答、JSONL 与运行终态。
- [ ] `#广播 状态` / `#广播 列表` / `#广播 重置` 输出正确且状态一致。
- [ ] `auth.admins` 含空白项时启动失败并指出字段。
- [ ] 实机 smoke：两名玩家验证 `@a` 可见性与请求者副本行为；未验证项如实标注“未实机验证”。

## Out of Scope

- DDUI 面板内的广播视图与跨连接 `host.events` 广播事件（事件流是连接级的）。
- 按连接 / 会话维度的广播、广播历史、撤回、限流或冷却。
- 用 `@a[name=!玩家]` 排除请求者：需要先实机验证 Bedrock 选择器支持，本任务不做。
- 广播思考过程、工具调用、错误详情。
- 跨服务器 / 跨存档广播。
- 独立管理密码或临时提权流程（本任务采用配置名单）。
