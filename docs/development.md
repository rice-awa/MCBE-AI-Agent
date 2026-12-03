# 开发指南

面向本仓库开发者的指南。协作与 Git 规范见 [`AGENTS.md`](../AGENTS.md)。

## 环境准备

- Python 3.11+，建议使用虚拟环境
- 依赖安装：`pip install -r requirements.txt`
- 配置初始化：`python cli.py init`（生成 `config.json` 与 `.env`，均不入库）

常用命令：

```bash
python cli.py init                     # 初始化配置
python cli.py info                     # 查看 provider 实例与摘要
python cli.py test-provider main       # 用一次真实请求测试 provider
python cli.py serve                    # 启动 Host + Agent
pytest                                 # 运行测试
ruff check .                           # 静态检查（以仓库配置为准）
```

## 架构速览

```text
原生聊天 / DDUI（产品 Addon，MCBEWS/2）
        ↕ mcbews:packet_v2 / stream/1
Host Gateway（McbeServer + server.v2 + hook/sink）
        ↕ 宿主业务方法（聊天、会话、文本流、快照）
AgentApplication（队列、每玩家串行、取消、历史）
        ↕
Agent 内核（Pydantic AI Agent + 四协议 Model registry + 上下文裁剪 + 工具注册）
        ↕
SnapshotGateway → server.v2.request("get_player_snapshot")
```

- Gateway 只管连接、身份、路由、交付和分片，不直接改历史。
- Agent 不导入 SDK DTO、DDUI 类型或分片逻辑。
- 线协议只有 MCBEWS/2；不保留 V1 双栈、V1 fallback 或旧 Addon 兼容。

## 目录速览

| 路径 | 职责 |
|------|------|
| `cli.py` | 应用入口；组装 `HostGatewayServer` + `AgentApplication` |
| `config/settings.py` | `config.json` 加载、provider 实例、Agent/流控/存储/Logfire 配置 |
| `config/observability.py` | Logfire 初始化与 instrumentation（Pydantic AI / httpx / 日志） |
| `core/session.py` | 连接/玩家运行时标识 |
| `services/gateway/` | MCBEWS/2 适配：server / hook / business / delivery / sink / session store |
| `services/agent/` | Model registry、上下文裁剪、工具、Agent 内核、AgentApplication、历史存储 |
| `MCBE-AI-Agent-addon/` | Minecraft 行为包 + 资源包（构建见其 README） |
| `tools/logfire_viewer.py` | 本地 Logfire trace 查看器（离线 FunctionModel 演示，不上传） |
| `docs/` | 协议、部署、开发文档 |

## 添加新的 LLM Provider 实例

Provider 实例写在 `config.json` 的 `providers` 下，字段为
`protocol` / `model` / `api_key` / `base_url` / `timeout` / `context_window`。
`protocol` 只接受：

- `openai-chat-completions`
- `openai-responses`
- `anthropic-messages`
- `google-generate-content`

实例名只是身份；第三方服务通过 `base_url` 与所选协议接入。`services/agent/providers.py`
的 `ModelRegistry` 显式构造 Model 与 Provider，不使用实例名拼 `vendor:model` 字符串。
原生 Ollama 已删除；需要 Ollama 时按 OpenAI 兼容协议显式配置。

## 添加一个只读世界能力

1. 产品 Addon 用 `registerCapability("method.name", handler)` 注册；
2. Host 在对应业务层通过 `server.v2.request(connection_id, "method.name", params)` 调用；
3. 在 `services/agent/tools.py` 增加工具，把结构化结果交给模型；
4. 工具必须区分「不可用 / 未执行 / 失败 / 结果未知」，不要返回预格式化字符串。

写入或高权限能力需要先设计审批、超时、失败与回退语义，再接入工具层。

## 测试

- 离线确定性测试使用 `FunctionModel`；不要请求真实付费 API。
- 真实 MCBE 验证必须在目标世界单独进行，未验证项要如实标注。
