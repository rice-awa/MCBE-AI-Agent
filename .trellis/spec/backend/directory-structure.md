# 目录与模块边界

## 当前目录布局

```text
MCBE-AI-Agent/
├── cli.py                         # Click CLI 与服务启动入口
├── config/                        # Settings、日志、脱敏
├── core/session.py                # 连接/玩家运行时标识、conversation id
├── models/                        # 跨层常量与 Minecraft 领域模型
├── services/
│   ├── agent/                     # AgentApplication、Agent 内核、Provider、上下文、历史
│   │   └── tools/                 # 工具定义（deps/world/command/wiki）与工具管理器
│   ├── gateway/                   # MCBEWS/2 宿主适配层、命令、交付、快照网关
│   └── auth/                      # JWT 认证
├── tests/                         # Python pytest（离线）
├── docs/                          # 使用与部署指南；开发文档在 .trellis/
├── config/templates/addon/        # 工作区导出模板资产（runtime/ 与 dev/，全离线）
├── MCBE-AI-Agent-addon/           # 独立的 Minecraft TypeScript Addon 工程
├── tools/check_sdk_wheel.py       # SDK wheel / MCBEWS/2 契约检查
├── config.example.json            # 普通配置模板
└── _version.py                    # 版本唯一真源
```

README 的结构说明不能替代这个目录清单；新增模块时以文件系统和本指南为准。

## 模块职责

- `config/` 只负责配置装载、验证、日志构建和敏感字段处理。不要把 Agent 业务逻辑放进 Settings。
- `core/session.py` 放不依赖具体 provider 或 Minecraft SDK 的运行时身份：连接/玩家运行时、
  conversation id 规范化、默认键。
- `models/` 放跨层常量和 Minecraft 领域数据模型；不要新增通用消息 DTO 或 HTTP 协议转换层。
- `services/agent/` 放 Agent 侧能力：
  - `application.py`：`AgentApplication`，队列、每玩家串行、取消、历史生命周期与会话管理；
  - `agent_core.py`：Pydantic AI Agent 构建与 `run_stream_events` 运行；
  - `providers.py`：`ModelRegistry`，四协议显式构造；
  - `context.py`：整轮上下文裁剪；
  - `history.py`：对话历史存储；
  - `tools/`：工具包 —— `deps.py`（`AgentDeps`）、`world.py`（四个只读世界工具）/ `command.py` /
    `wiki.py` / `dynamic_js.py` / `workspace.py` / `export.py`（按职责分模块的工具实现）、
    `manager.py`（`ToolSpec` / `TOOL_REGISTRY` / `ToolManager` /
    `ToolConfigurationError`）。`agent_core.py` 只从 `ToolManager` 取工具
    列表，不直接 import 各工具模块。工具模块按**能力域**划分，不按注入的网关划分：
    `get_player_snapshot` 虽然走 `AgentDeps.snapshots`（`SnapshotGateway`），仍与其它只读
    世界工具同放 `world.py`；
  - `export/`：工作区导出（纯 Python 库，不导入 SDK/DTO、不发网络请求）——
    `models.py`（结果与错误码）、`compiler.py`（本次快照的 esbuild 编译与依赖图）、
    `templates.py`（`config/templates/addon/` 加载与占位符渲染）、`runtime_pack.py` /
    `dev_project.py`（两种产物组装）、`service.py`（门禁、源码快照、临时目录与原子改名）、
    `audit.py`（`kind: "export"` 审计）；
  - `contracts.py` / `events.py`：快照契约、事件与提交结果。
- `services/gateway/` 是 `mcbe-ws-sdk` 的宿主适配层：
  - `server.py` 组装 `McbeServer` 与宿主协作者；
  - `hook.py` 实现五个连接钩子；
  - `business.py` 注册 `host.chat.submit` / `host.session.request` / `host.events`；
  - `commands/` 定义命令、首词索引、用法和访问条件；`command_handlers.py` 执行业务动作；
  - `delivery.py` 合并文本流增量并发送 tellraw；
  - `sink.py` 实现 `ResponseSink`；`session_store.py` 管理登录态与玩家桶；
  - `agent_gateway.py` 是 `get_player_snapshot` 的 `SnapshotGateway` 适配；
  - `settings_map.py` 把 Settings 映射为 SDK `GatewaySettings`。
- `services/auth/` 只维护 JWT 认证边界；不要在命令处理器中复制 token 解析规则。
- `tests/` 与被测边界保持平行命名，例如 `tests/test_agent_minimal.py` 覆盖 Agent 核心，
  `tests/test_gateway_v2.py` 覆盖 Gateway 业务与交付。

本项目没有 ORM、数据库迁移或查询层。对话历史使用配置指定的 JSON 文件；不要为了"整齐"
新增数据库或插件框架抽象。

## 新增代码放置规则

1. 先在现有目录中找到拥有该职责的模块，再决定是否新增文件；不要把新逻辑塞进 `cli.py`。
2. 新的厂内业务方法注册在 `services/gateway/business.py`；新的只读世界能力同时需要
   Addon `registerCapability`、Gateway 调用点、Agent 工具与契约测试。
3. 新的 Gateway 行为放 `services/gateway/`，但 WebSocket / 分片 / 桥协议的通用实现仍由
   `mcbe-ws-sdk` 拥有。
4. 新的 Agent 工具放 `services/agent/tools/` 包内（按职责选模块或新增模块），并在
   `services/agent/tools/manager.py` 的 `TOOL_REGISTRY` 登记一行；工具必须区分
   「不可用 / 未执行 / 失败 / 结果未知」，不要返回预格式化字符串。
5. 运行时数据目录 `data/`、日志目录 `logs/` 和本地 `config.json` / `.env` 不属于源代码提交；
   测试使用 `tmp_path` 或显式临时路径。

Python 使用 4 空格缩进，模块和函数使用 `snake_case`，类使用 `PascalCase`，常量使用
`UPPER_CASE`。公共导出由模块自己的 `__all__` 或明确的顶层定义表达，避免循环导入。

代表性实现：[`core/session.py`](../../../core/session.py)、
[`services/gateway/server.py`](../../../services/gateway/server.py)、
[`services/agent/application.py`](../../../services/agent/application.py)。
