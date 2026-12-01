# 配置与敏感信息

## 配置来源

运行时配置分成两层：

- `config.json` 保存普通应用配置，模板是 [`config.example.json`](../../../config.example.json)。
- `.env` 保存密钥、密码等敏感值，模板是 [`.env.example`](../../../.env.example)。
  `config.json` 中通过 `${VAR}` 引用这些值；`.env` 和 `config.json` 都不提交。

[`config/settings.py`](../../../config/settings.py) 负责读取 JSON、加载 `.env` / 进程环境
变量、解析 `${VAR}`、校验必填路径并构造 Pydantic `Settings`。进程环境变量覆盖同名 dotenv
值。所有配置模型默认 `extra="forbid"`：拼错的字段会在启动时失败，而不是被静默忽略。

## Provider 实例

`providers` 是命名实例字典：

```json
{
  "providers": {
    "default": "main",
    "main": {
      "protocol": "openai-chat-completions",
      "model": "deepseek-chat",
      "api_key": "${DEEPSEEK_API_KEY}",
      "base_url": "https://api.deepseek.com",
      "timeout": 60,
      "context_window": 128000
    }
  }
}
```

- `protocol` 只接受 `openai-chat-completions` / `openai-responses` /
  `anthropic-messages` / `google-generate-content`。
- 实例名只是身份；第三方服务通过 `base_url` 接入，不要用实例名拼 `vendor:model` 字符串。
- `default` 必须指向一个存在的实例。
- 旧版扁平 provider 字段（`deepseek_api_key` 等）不再接受，必须迁移为实例格式。

## 新增配置字段

1. 在 `config.example.json` 写入可运行的默认值和正确的嵌套路径。
2. 在 `config/settings.py` 的对应 Pydantic 模型中声明类型、默认值和验证规则。
3. 如果 Settings 会映射给 SDK，在 `services/gateway/settings_map.py` 中显式转换。
4. 增加相邻测试，覆盖默认值、缺失字段、环境变量引用和非法值
   （参考 [`tests/test_cli_config_validation.py`](../../../tests/test_cli_config_validation.py)）。
5. 在 `README.md` / `CLAUDE.md` 的配置表中补充用户可见字段；密钥只写变量名。

新增敏感字段只放 `.env.example` 和配置引用中，不要把 API key、JWT secret、WebSocket
密码、完整凭据或 token 写入 Python 默认值或日志。

## 兼容和迁移

- 配置错误要在启动边界快速失败，并指出 JSON 路径和环境变量名；不要等到第一次聊天才暴露
  缺失配置。
- 旧 `data/conversations`、Task Harness、Trace、MCP 等配置已删除；提供明确的未知字段错误
  即可，不恢复兼容读取。
- `mcbe-ws-sdk==0.3.1` 是当前依赖；发布门禁使用 `tools/check_sdk_wheel.py` 验证 wheel
  metadata、MCBEWS/2 符号和已删除的 MCBEWS/1 符号，不得用 nested editable checkout 掩盖
  缺失 API。
