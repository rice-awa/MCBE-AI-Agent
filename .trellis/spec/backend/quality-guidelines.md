# 质量与测试

## 基本工具链

- Python 3.11+，4 空格缩进；模块/函数 `snake_case`，类 `PascalCase`，常量 `UPPER_CASE`。
- [`pyproject.toml`](../../../pyproject.toml) 是 Ruff、mypy 和 pytest 的配置源：行宽 100，
  Ruff 启用 `E/F/W/I/UP/B/C4/SIM`，mypy 使用 strict，pytest 默认排除 `live` marker，
  `asyncio_mode = "auto"`。
- 依赖和运行命令以 [`requirements.txt`](../../../requirements.txt)、`README.md` 和
  `CLAUDE.md` 为准，不在单个任务中引入未配置的新工具链。

## 测试要求

新增功能或修复 bug 必须补充相邻测试；测试优先验证公开边界和失败路径，而不是依赖私有实现
细节。现有测试模式包括：

- Agent 运行使用 Pydantic AI `FunctionModel` 做确定性离线测试，不请求真实付费 API
  （参考 [`tests/test_agent_minimal.py`](../../../tests/test_agent_minimal.py)）。
- Gateway 业务、交付和两玩家隔离使用 fake sink / fake registry / 临时历史目录测试
  （参考 [`tests/test_gateway_v2.py`](../../../tests/test_gateway_v2.py)）。
- 配置测试覆盖默认值、旧扁平 provider 被拒、`${VAR}` 缺失时指出路径
  （参考 [`tests/test_cli_config_validation.py`](../../../tests/test_cli_config_validation.py)）。
- 日志测试通过 `Settings.logging` 驱动目录、文件名与轮转。
- 外部 provider、Minecraft 世界和真实网络不进入默认测试；需要真实连接的测试使用 `live`
  marker，因此 `pytest` 默认不会运行它们。

## 必须遵守的项目约束

- 玩家相关状态必须显式携带 `player_name` / `sender`，并使用会话 Store 的分桶 API。
- 长文本下行必须经过 `services/gateway/delivery.py` 或 SDK delivery；不要复制
  `commandLine`、tellraw、scriptevent 分片。
- Python 服务保持异步边界：钩子不等待 LLM；队列负责解耦；生命周期停止要清理后台任务和
  连接资源。
- Pydantic 配置、事件、工具结果与 `RunOutcome` 是跨层契约；不要让消费者各自定义同一字段
  的私有解释。
- 只有最终 `AgentRunResultEvent` 算成功；不要把超时/取消/异常测试改成期望成功。
- SDK 依赖契约必须在 wheel 安装后的隔离环境验证，使用
  [`tools/check_sdk_wheel.py`](../../../tools/check_sdk_wheel.py)；不得让 editable source 掩盖
  public API 漂移。
- `command_line_byte_budget=461` 是 empirical 兼容预算；Unicode 分片测试应覆盖 CJK、emoji
  和 wrapper 完整 UTF-8 字节数，而不是把 461 写成官方 API 上限。
- 不提交 `.env`、`config.json`、`data/`、`logs/`、密钥、缓存、编译产物或真实服务输出。
- 模块与函数的 docstring 描述当前行为与契约，不写重构史：不写"把旧 X / Y 收敛为 Z"、
  "只保留两个入口"、"不再暴露给模型"、"已删除 / 已移除"一类表述。历史变更记录在
  `CHANGELOG.md` 与 `docs/dev/` 的记录文档里。

## 提交前检查

```bash
pytest
```

如果环境安装了仓库配置中声明的工具，再运行 ruff 与 mypy；否则至少运行受影响的 pytest，并在
交付说明中记录未运行的检查。涉及 Addon 时，还要进入 `MCBE-AI-Agent-addon/` 运行
`pnpm protocol:check`、`pnpm test`，必要时运行 `pnpm build` 和 `pnpm lint`。

两个已知的工具链陷阱：

- `mypy .` 在本仓库无法运行：目录名 `MCBE-AI-Agent` 含连字符，mypy 直接报
  `contains __init__.py but is not a valid Python package name`。改为对具体路径运行
  `mypy --explicit-package-bases services/agent/... config/... cli.py`。仓库存在与具体改动
  无关的既有类型错误；判断标准是本次改动文件没有新增错误，而不是整体零错误。
- `ruff check .` 同样存在既有报错（数量随时间变化）。至少对本次改动文件运行
  `ruff check <paths>`，并在交付说明里区分既有报错与新增报错。
