# 执行计划：AI 消息广播（全服 / 指定玩家）

需求见 `prd.md`，契约见 `design.md`。按批次执行，每批结束跑对应验证。

## 批次 0：配置与命令树

- [ ] `config/settings.py`：`AuthConfig.admins: list[str] = []` + validator
      （去空白、拒绝空项、casefold 去重）。
- [ ] `config/settings.py`：`StorageConfig.broadcast_file: Path = Path("data/broadcast.json")`。
- [ ] `config/settings.py`：`SUPPORTED_COMMAND_TYPES` 增加 `"broadcast"`。
- [ ] `config/settings.py`：`_default_command_tree()` 增加 `#广播` / `#broadcast` 节点。
- [ ] `config.example.json`：`auth.admins` 与 `storage.broadcast_file` 示例；
      本地 `config.json`（gitignored）同步补 `#广播` 节点与 `auth.admins`，否则现有配置
      会整体覆盖默认命令树。

验证：`pytest tests/test_cli_config_validation.py -q`；`python cli.py info` 能启动。

## 批次 1：广播核心模块

- [ ] 新增 `services/gateway/broadcast.py`：
      `BroadcastState` / `BroadcastStore` / `BroadcastPolicy` / `BroadcastSink` /
      `make_broadcast_sender` / `is_admin`。
- [ ] 持久化：临时文件 + `os.replace`，`asyncio.to_thread` 调用；加载失败回落默认关闭。
- [ ] `BroadcastPolicy.update` 用 `asyncio.Lock` 串行化读改写；先写盘再换内存。
- [ ] `BroadcastSink`：转发全部事件；`RunCompleted` 时向 `@a` 发提问与回答；
      广播异常吞掉并记日志；`reset()` 转发 inner。
- [ ] 名称匹配统一 `casefold()`。

验证：新增 `tests/test_broadcast.py`（判定、持久化 roundtrip、完成/失败/取消、异常吞掉、
reset 转发、管理员匹配）。

## 批次 2：接入两条聊天路径与管理命令

- [ ] `services/gateway/server.py`：构造 `BroadcastStore` + `BroadcastPolicy`，注入
      `HostCommandHandlers` 与 `HostBusiness`。
- [ ] `services/gateway/command_handlers.py`：`_build_sink` 按策略包 `BroadcastSink`；
      `handle_command` 增加 `broadcast` 分支；新增 `handle_broadcast` 解析
      `状态/全服/玩家/列表/重置`。
- [ ] `services/gateway/business.py`：`_build_sink` 同样包 `BroadcastSink`。
- [ ] 非管理员拒绝、未登录沿用现有入口、非法参数不改变状态。
- [ ] 广播回执使用现有 `_reply` 的颜色与前缀约定。

验证：扩展 `tests/test_broadcast.py`（命令解析、权限、状态变更、DDUI 路径）；
`pytest -q`。

## 批次 3：CLI 与文档

- [ ] `cli.py info()`：打印 `auth.admins`、`storage.broadcast_file`、加载到的广播状态。
- [ ] `config.example.json`、`README.md` 配置表、`CLAUDE.md` 命令表 / 配置段、
      `docs/dev/development.md` 补 `#广播` 与 `auth.admins`。
- [ ] `CHANGELOG.md` 记一条。
- [ ] `prompts/system.md` 不需要改（广播是宿主呈现层，不影响模型）。

验证：`pytest -q`；`python cli.py info`；`python cli.py serve --dev` 手动跑命令。

## 批次 4：实机 smoke（实现完成后单独做）

- [ ] 两名玩家各自连接：默认状态下互不可见。
- [ ] `#广播 全服 on`：A 的提问与回答出现在 B 的聊天栏；A 的流式输出正常。
- [ ] `#广播 全服 off` + `#广播 玩家 A on`：只有 A 被广播。
- [ ] 重启服务：状态与名单保留。
- [ ] 非管理员执行管理命令被拒绝。
- [ ] 长回答（>461 字节）广播分片正常，不触发 `commandRequest` 拒绝。
- [ ] 请求者收到广播副本的行为记录在案。
- [ ] 未实机验证项在任务收尾时如实标注。
