"""应用配置。

配置形状（``config.json``）::

    {
      "server": {"host": "0.0.0.0", "port": 8080},
      "auth": {
        "jwt_secret": "${SECRET_KEY}",
        "jwt_expiration": 1800,
        "jwt_algorithm": "HS256",
        "default_password": "${WEBSOCKET_PASSWORD}"
      },
      "providers": {
        "default": "main",
        "main": {
          "protocol": "openai-chat-completions",
          "model": "your-model",
          "api_key": "${OPENAI_API_KEY}",
          "base_url": null,
          "timeout": 60,
          "context_window": 128000
        }
      },
      "agent": {"system_prompt_file": "prompts/system.md", "thinking": true, ...},
      "flow_control": {...},
      "websocket": {...},
      "minecraft": {...},
      "storage": {...},
      "logging": {...}
    }

``providers.<instance>`` 的 ``protocol`` 只接受四种值：

- ``openai-chat-completions``
- ``openai-responses``
- ``anthropic-messages``
- ``google-generate-content``

实例名只是身份，不会根据名字猜测端点。第三方服务请显式设置 ``base_url``。
旧的四厂商扁平字段（``deepseek_api_key`` 等）与原生 Ollama 配置不再接受，
加载失败时错误信息会给出 JSON 路径与示例。
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

PROTOCOLS = (
    "openai-chat-completions",
    "openai-responses",
    "anthropic-messages",
    "google-generate-content",
)
Protocol = Literal[
    "openai-chat-completions",
    "openai-responses",
    "anthropic-messages",
    "google-generate-content",
]

ThinkingEffort = Literal["minimal", "low", "medium", "high", "xhigh", "max"]
ThinkingLevel = bool | ThinkingEffort
ProviderVendor = Literal["deepseek"]
_THINKING_EFFORTS = frozenset(
    {"minimal", "low", "medium", "high", "xhigh", "max"}
)
_OPENAI_PROTOCOLS = frozenset(
    {"openai-chat-completions", "openai-responses"}
)
# ``deepseek-chat`` 不支持思考，配 thinking 只会静默失效；项目不再接受该模型。
_UNSUPPORTED_MODELS = frozenset({"deepseek-chat"})

CONFIG_FILE = Path("config.json")
DOTENV_FILE = Path(".env")
_ENV_REF_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


# ---------------------------------------------------------------------------
# 基础加载工具
# ---------------------------------------------------------------------------


def _parse_dotenv_line(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    key, value = stripped.split("=", 1)
    key = key.strip()
    value = value.strip()
    if not key:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    return key, value


def _load_dotenv(path: Path = DOTENV_FILE) -> dict[str, str]:
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parsed = _parse_dotenv_line(line)
        if parsed is not None:
            key, value = parsed
            values[key] = value
    return values


def _secret_environment() -> dict[str, str]:
    values = _load_dotenv()
    values.update(os.environ)
    return values


def secret_environment() -> dict[str, str]:
    """``.env`` 与进程环境的合并视图（进程环境优先）。"""

    return _secret_environment()


def _resolve_env_refs(value: Any, env: dict[str, str], path: str = "") -> Any:
    if isinstance(value, dict):
        return {
            key: _resolve_env_refs(child, env, f"{path}.{key}" if path else str(key))
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [
            _resolve_env_refs(child, env, f"{path}[{index}]")
            for index, child in enumerate(value)
        ]
    if not isinstance(value, str):
        return value

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        resolved = env.get(name)
        if resolved is None or resolved == "":
            location = path or "<root>"
            raise ValueError(
                f"missing environment variable {name!r} for config path {location}"
            )
        return resolved

    return _ENV_REF_PATTERN.sub(replace, value)


def _provider_api_key_var(value: Any) -> str | None:
    """``api_key`` 整串就是一个 ``${VAR}`` 时返回变量名。"""

    if not isinstance(value, str):
        return None
    match = _ENV_REF_PATTERN.fullmatch(value.strip())
    return match.group(1) if match is not None else None


def _drop_blank_provider_keys(
    raw: dict[str, Any], env: dict[str, str]
) -> dict[str, str | None]:
    """把解析不出值的 provider ``api_key`` 降级为 ``None``，返回实例 → 变量名。

    只有 ``providers.<name>.api_key`` 才放宽：整串是 ``${VAR}`` 且变量缺失或为空，
    或配置里直接写成空字符串时，只让该实例暂不可用并给出警告，不阻塞启动。返回值是
    实例名 → 需要填写的环境变量名，配置本身为空时为 ``None``。其他位置的 ``${VAR}``
    （``auth`` 的密钥与密码等）仍由 ``_resolve_env_refs`` 严格解析，缺失必须失败。
    """

    providers = raw.get("providers")
    if not isinstance(providers, dict):
        return {}
    missing: dict[str, str | None] = {}
    for name, instance in providers.items():
        if name == "default" or not isinstance(instance, dict):
            continue
        value = instance.get("api_key")
        if isinstance(value, str) and not value.strip():
            instance["api_key"] = None
            missing[str(name)] = None
            continue
        env_name = _provider_api_key_var(value)
        if env_name is None or env.get(env_name):
            continue
        instance["api_key"] = None
        missing[str(name)] = env_name
    return missing


# ---------------------------------------------------------------------------
# Provider 配置
# ---------------------------------------------------------------------------


class ProviderConfig(BaseModel):
    """一个 LLM 实例的显式配置。"""

    model_config = ConfigDict(extra="forbid")

    protocol: Protocol
    model: str
    # Never include credentials in ``repr`` / debug dumps.
    api_key: str | None = Field(default=None, repr=False)
    base_url: str | None = None
    timeout: float | None = Field(default=None, gt=0)
    context_window: int = Field(default=128_000, gt=0)
    vendor: ProviderVendor | None = None

    @field_validator("model")
    @classmethod
    def _model_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("model must not be blank")
        return value

    @field_validator("base_url")
    @classmethod
    def _normalize_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().rstrip("/")
        return value or None

    @model_validator(mode="after")
    def _vendor_protocol(self) -> ProviderConfig:
        if self.vendor is not None and self.protocol not in _OPENAI_PROTOCOLS:
            raise ValueError(
                "provider vendor is only supported for OpenAI-compatible protocols"
            )
        return self

    @model_validator(mode="after")
    def _supported_model(self) -> ProviderConfig:
        if self.model in _UNSUPPORTED_MODELS:
            raise ValueError(
                f"{self.model} is not supported; "
                "use a thinking-capable model such as deepseek-v4-flash"
            )
        return self


class ProvidersConfig(BaseModel):
    """``providers.default`` + 任意数量的 ``providers.<instance>``。"""

    model_config = ConfigDict(extra="forbid")

    default: str = "main"
    instances: dict[str, ProviderConfig] = Field(default_factory=dict)
    # 由 ``load_settings`` 注入：实例名 → 缺失（或为空）的 API Key 环境变量名。
    _missing_api_keys: dict[str, str | None] = PrivateAttr(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _collect_instances(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        default = data.get("default", "main")
        instances: dict[str, Any] = {}
        for key, value in data.items():
            if key == "default":
                continue
            instances[key] = value
        return {"default": default, "instances": instances}

    @model_validator(mode="after")
    def _default_exists(self) -> ProvidersConfig:
        if self.instances and self.default not in self.instances:
            raise ValueError(
                f"providers.default {self.default!r} does not exist; "
                f"available instances: {', '.join(sorted(self.instances)) or '<none>'}"
            )
        return self

    def get(self, name: str | None = None) -> ProviderConfig:
        key = name or self.default
        try:
            return self.instances[key]
        except KeyError as exc:
            raise KeyError(
                f"unknown provider instance {key!r}; "
                f"available instances: {', '.join(sorted(self.instances)) or '<none>'}"
            ) from exc

    def names(self) -> list[str]:
        return list(self.instances)

    def record_missing_api_keys(self, missing: dict[str, str | None]) -> None:
        """加载期记录：实例名 → 解析不到值的环境变量名（配置为空时为 ``None``）。"""

        self._missing_api_keys = dict(missing)

    def missing_api_keys(self) -> dict[str, str | None]:
        """缺少 API Key 的实例 → 需要填写的环境变量名；可用于启动警告。"""

        return dict(self._missing_api_keys)


def _default_providers() -> ProvidersConfig:
    """Unit tests and ``Settings()`` construction need a valid instance."""

    return ProvidersConfig.model_validate(
        {
            "default": "main",
            "main": {
                "protocol": "openai-chat-completions",
                "model": "gpt-4o-mini",
            },
        }
    )


# ---------------------------------------------------------------------------
# Agent / 传输 / 存储配置
# ---------------------------------------------------------------------------


DEFAULT_COMMAND_DENYLIST: tuple[str, ...] = (
    "stop",
    "reload",
    "kick",
    "op",
    "deop",
    "permission",
    "whitelist",
    "allowlist",
)


class CompactionConfig(BaseModel):
    """摘要式上下文自动压缩的开关与预算。

    ``provider`` 为 ``None`` 时使用本轮解析出的 provider 实例；否则必须是已配置的
    实例名（由 ``AgentApplication.__init__`` 在监听前校验）。

    触发阈值二选一：``trigger_tokens``（绝对 token）或 ``trigger_ratio``（占模型窗口
    的比例）；两者都为 ``null`` 时使用 ``token_budget(...)`` 算出的真实预算。阈值会与
    真实预算取 ``min``，只允许提前压缩，不允许越过窗口。``keep_ratio`` 决定压缩后保留
    的逐字尾部占阈值的比例，必须小于 1 才能留出回差。
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    notify_in_game: bool = True
    summary_max_tokens: int = Field(default=1200, ge=100)
    timeout_seconds: float = Field(default=30.0, gt=0)
    provider: str | None = None
    trigger_tokens: int | None = Field(default=None, ge=1)
    trigger_ratio: float | None = Field(default=None, gt=0, le=1)
    keep_ratio: float = Field(default=0.6, gt=0, lt=1)

    @model_validator(mode="after")
    def _exclusive_trigger(self) -> CompactionConfig:
        if self.trigger_tokens is None and "trigger_ratio" not in self.model_fields_set:
            self.trigger_ratio = 0.75
        if self.trigger_tokens is not None and self.trigger_ratio is not None:
            raise ValueError("trigger_tokens 与 trigger_ratio 互斥，只能配置一个")
        return self

    @field_validator("enabled", "notify_in_game", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value

    @field_validator("provider", mode="before")
    @classmethod
    def _normalize_provider(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("provider must be null or a non-empty instance name")
        return value.strip()


class MidTurnConfig(BaseModel):
    """回合中途消息的受理语义。

    ``steer``：玩家在活跃 run 期间再发一条消息时，把它注入当前 run 的下一次
    model request；``queue``：作为独立的一轮排在当前轮之后（原有行为）。
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["steer", "queue"] = "steer"
    notify_in_game: bool = True

    @field_validator("notify_in_game", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value


class FaultFeedbackConfig(BaseModel):
    """脚本故障的主动诊断：每次发布最多一次额外模型请求。

    ``enabled=false`` 只关闭主动诊断；同轮自然请求里的故障注入仍然生效。
    ``reserve_tokens`` 是为故障诊断单独预留的 token（按实际渲染含标签计算），
    不从普通提醒预算里扣；``cooldown_seconds`` 合并同一玩家连续到达的故障。
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    reserve_tokens: int = Field(default=512, ge=64, le=512)
    cooldown_seconds: float = Field(default=30.0, ge=0)

    @field_validator("enabled", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value


class DynamicJsConfig(BaseModel):
    """管理员动态 JS 执行器（``script_eval``）的开关与上限。

    这里只在 ``enabled=true`` 时校验路径；``V2DynamicCodeGateway`` 在网关构造时
    无条件读取 ``guards_file`` 并检查 ``audit_file`` 父目录，因为两者是部署资产
    而不是运行时功能开关。
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    max_code_bytes: int = Field(default=16384, ge=1, le=16384)
    timeout_ms: int = Field(default=3000, ge=100, le=3000)
    max_subscriptions: int = Field(default=32, ge=1, le=256)
    guards_file: Path = Path(
        "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
    )
    audit_file: Path = Path("data/dynamic_js_audit.jsonl")
    notify_risk: bool = True
    allow_commands: bool = True
    fault_feedback: FaultFeedbackConfig = Field(default_factory=FaultFeedbackConfig)

    @field_validator("enabled", "notify_risk", "allow_commands", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value

    @field_validator("guards_file", "audit_file", mode="before")
    @classmethod
    def _path_not_blank(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            raise ValueError("path must not be blank")
        return value

    @model_validator(mode="after")
    def _validate_runtime_paths(self) -> DynamicJsConfig:
        if not self.enabled:
            return self
        path = self.guards_file
        if not path.is_file():
            raise ValueError(
                f"agent.dynamic_js.guards_file does not exist or is not a file: {path}"
            )
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"agent.dynamic_js.guards_file is not valid JSON: {path}: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise ValueError(
                f"agent.dynamic_js.guards_file root must be an object: {path}"
            )
        for key in ("banned_keywords", "banned_identifiers"):
            value = raw.get(key)
            if not isinstance(value, list) or not all(
                isinstance(item, str) and item.strip() for item in value
            ):
                raise ValueError(
                    "agent.dynamic_js.guards_file field "
                    f"{key!r} must be a list of non-empty strings: {path}"
                )
        if not self.audit_file.parent.exists():
            raise ValueError(
                "agent.dynamic_js.audit_file parent directory does not exist: "
                f"{self.audit_file.parent}"
            )
        return self


class McpServerConfig(BaseModel):
    """一个 MCP server：HTTP（streamable）或 stdio。

    两种 transport 的字段互斥：``http`` 必须有 ``url``，不得带 ``command`` /
    ``args`` / ``env`` / ``cwd``；``stdio`` 必须有 ``command``，不得带 ``url``。
    缺字段或混用字段在启动边界失败，避免配置看起来生效但实际没连上。
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    transport: Literal["http", "stdio"] = "http"
    enabled: bool = True
    url: str | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    timeout_seconds: float = Field(default=10.0, gt=0)

    @field_validator("name", "command", "url", "cwd", mode="before")
    @classmethod
    def _normalize_text(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be a string")
        return value.strip()

    @field_validator("name", "command", "url", "cwd")
    @classmethod
    def _non_blank_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("enabled", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value

    @field_validator("env")
    @classmethod
    def _env_values_are_strings(cls, value: dict[str, str]) -> dict[str, str]:
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("env keys must be non-empty strings")
            if not isinstance(item, str):
                raise ValueError("env values must be strings")
        return value

    @model_validator(mode="after")
    def _validate_transport_fields(self) -> McpServerConfig:
        if self.name is None or not self.name.strip():
            raise ValueError("agent.mcp.servers[].name must not be blank")
        if self.transport == "http":
            if self.url is None:
                raise ValueError(
                    "agent.mcp server with transport='http' requires 'url'"
                )
            if not self.url.startswith(("http://", "https://")):
                raise ValueError(
                    "agent.mcp server 'url' must start with http:// or https://"
                )
            if self.command is not None or self.args or self.env or self.cwd:
                raise ValueError(
                    "agent.mcp server with transport='http' must not set "
                    "command/args/env/cwd"
                )
        else:
            if self.command is None:
                raise ValueError(
                    "agent.mcp server with transport='stdio' requires 'command'"
                )
            if self.url is not None:
                raise ValueError(
                    "agent.mcp server with transport='stdio' must not set 'url'"
                )
        return self


def _default_mcp_servers() -> list[McpServerConfig]:
    """内置只读 SAPI 文档 MCP；关闭 ``agent.mcp.enabled`` 时零网络请求。"""

    return [
        McpServerConfig(
            name="sapi_docs",
            transport="http",
            enabled=True,
            url="https://sapi.dogelake.cn/mcp",
            timeout_seconds=10.0,
        )
    ]


class McpConfig(BaseModel):
    """MCP 接入配置（只读查询；不提供写入能力）。

    ``enabled`` 为 ``false`` 时不构造 client、不发起连接、不显示任何 MCP 工具。
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    servers: list[McpServerConfig] = Field(default_factory=_default_mcp_servers)

    @field_validator("enabled", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value

    @model_validator(mode="after")
    def _validate_unique_names(self) -> McpConfig:
        names = [server.name for server in self.servers]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(
                "agent.mcp.servers names must be unique: " + ", ".join(duplicates)
            )
        return self


_SAFE_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")


def _non_blank(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be blank")
    return value


class ExportConfig(BaseModel):
    """工作区导出（独立 addon）的开关、模板与上限。

    关闭时工具强制禁用、不构造 exporter、不建产物目录、也不校验模板。
    开启后 ``template_dir`` 必须是含 ``runtime/`` 与 ``dev/`` 的目录（部署资产，
    与 ``guards_file`` 同口径），否则启动失败。
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    template_dir: Path = Path("config/templates/addon")
    output_dir: Path = Path("data/exports")
    server_id: str = "default"
    entry: str = "src/main.ts"
    esbuild_path: str = "esbuild"
    compile_timeout_seconds: float = Field(default=60.0, gt=0)
    max_export_bytes: int = Field(default=8_388_608, ge=1)
    keep_exports: int = Field(default=5, ge=1)
    include_pack_icon: bool = True
    script_eval: bool = False
    pack_name_prefix: str = "mcbe-ai-export"

    @field_validator("enabled", "include_pack_icon", "script_eval", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value

    @field_validator("template_dir", "output_dir", mode="before")
    @classmethod
    def _path_not_blank(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            raise ValueError("path must not be blank")
        return value

    @field_validator("entry", "esbuild_path", mode="before")
    @classmethod
    def _text_not_blank(cls, value: Any) -> Any:
        if not isinstance(value, str):
            raise ValueError("must be a string")
        return _non_blank(value)

    @field_validator("server_id", "pack_name_prefix")
    @classmethod
    def _safe_segment(cls, value: str) -> str:
        value = _non_blank(value)
        if not _SAFE_PATH_SEGMENT.fullmatch(value):
            raise ValueError(
                "must contain only letters, digits, dots, dashes or underscores"
            )
        return value

    @model_validator(mode="after")
    def _validate_templates(self) -> ExportConfig:
        if not self.enabled:
            return self
        root = self.template_dir
        if not root.is_dir():
            raise ValueError(
                f"agent.workspace.export.template_dir is not a directory: {root}"
            )
        for mode_dir in ("runtime", "dev"):
            if not (root / mode_dir).is_dir():
                raise ValueError(
                    "agent.workspace.export.template_dir is missing "
                    f"{mode_dir}/: {root}"
                )
        return self


class WorkspaceConfig(BaseModel):
    """世界级工作区（文件工具与世界级写锁）的开关与上限。

    关闭时整个功能不构造：不建目录、不注册文件工具、也不挂载 workspace。
    文件读取上限透传给 Harness ``FileSystem``；路径合法性与目录创建在
    ``AgentApplication.start()`` 处理。
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    root_dir: Path = Path("data/workspaces")
    lock_lease_seconds: float = Field(default=300.0, gt=0)
    max_read_lines: int = Field(default=2000, ge=1)
    max_read_chars: int = Field(default=50_000, ge=1)
    max_list_results: int = Field(default=1000, ge=1)
    max_search_results: int = Field(default=1000, ge=1)
    export: ExportConfig = Field(default_factory=ExportConfig)

    @field_validator("enabled", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value

    @field_validator("root_dir", mode="before")
    @classmethod
    def _path_not_blank(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            raise ValueError("root_dir must not be blank")
        return value

    @model_validator(mode="after")
    def _export_requires_workspace(self) -> WorkspaceConfig:
        # 导出的输入就是工作区根目录；没有工作区时开启导出只会得到一个永远失败
        # 的开关，所以在启动边界直接拒绝。
        if self.export.enabled and not self.enabled:
            raise ValueError(
                "agent.workspace.export.enabled=true requires "
                "agent.workspace.enabled=true"
            )
        return self


class AgentConfig(BaseModel):
    """Agent 的运行配置。"""

    model_config = ConfigDict(extra="forbid")

    system_prompt_file: Path = Path("prompts/system.md")
    thinking: ThinkingLevel = True
    # 交付层开关：决定是否把模型返回的思考内容发到游戏内，不参与模型请求。
    show_thinking: bool = False
    # 模型请求开关：向 provider 请求思考摘要/原文；None 表示不写入该字段。
    thinking_summary: bool | None = None
    context_output_reserve_tokens: int = Field(default=16_384, ge=0)
    # 每轮注入的 <system-reminder> 文本预算（token，与裁剪同一估算口径）。
    reminder_max_tokens: int = Field(default=2048, ge=1)
    compaction: CompactionConfig = Field(default_factory=CompactionConfig)
    mid_turn: MidTurnConfig = Field(default_factory=MidTurnConfig)
    request_limit: int = Field(default=300, ge=1)
    tool_calls_limit: int = Field(default=1000, ge=1)
    run_timeout: float | None = Field(default=3600.0, gt=0)
    request_timeout: float = Field(default=300.0, gt=0)
    idle_timeout: float = Field(default=300.0, gt=0)
    agent_retries: int = Field(default=5, ge=0)
    max_pending_per_player: int = Field(default=4, ge=1)
    wiki_base_url: str = "https://mcwiki.rice-awa.top"
    wiki_timeout_seconds: float = Field(default=10.0, gt=0)
    wiki_max_chars: int = Field(default=8000, ge=500)
    mcp: McpConfig = Field(default_factory=McpConfig)
    dynamic_js: DynamicJsConfig = Field(default_factory=DynamicJsConfig)
    workspace: WorkspaceConfig = Field(default_factory=WorkspaceConfig)
    command_denylist: list[str] = Field(
        default_factory=lambda: list(DEFAULT_COMMAND_DENYLIST)
    )
    # 工具开关（配置期生效，改配置后重启）：enabled_tools 存在时以它为准，
    # disabled_tools 被忽略。工具名是否存在于注册表由工具管理器在启动边界判断。
    enabled_tools: list[str] | None = None
    disabled_tools: list[str] = Field(default_factory=list)

    def output_reserve_for(self, context_window: int) -> int:
        """小窗口至少留出四分之三给输入。"""
        return min(self.context_output_reserve_tokens, context_window // 4)

    @field_validator("wiki_base_url")
    @classmethod
    def _valid_wiki_base_url(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ValueError("wiki_base_url must start with http:// or https://")
        return url

    @field_validator("command_denylist")
    @classmethod
    def _normalize_command_denylist(cls, value: list[str]) -> list[str]:
        if not isinstance(value, list):
            raise ValueError("command_denylist must be a list of command names")
        normalized: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("command_denylist entries must be non-empty strings")
            token = item.strip().lower()
            normalized.append(token[1:] if token.startswith("/") else token)
        return normalized

    @field_validator("enabled_tools", "disabled_tools")
    @classmethod
    def _normalize_tool_names(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not isinstance(value, list):
            raise ValueError("tool lists must be lists of tool names")
        normalized: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("tool name entries must be non-empty strings")
            normalized.append(item.strip())
        return normalized

    @field_validator("system_prompt_file", mode="before")
    @classmethod
    def _system_prompt_file_not_blank(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            raise ValueError("system_prompt_file must not be blank")
        return value

    @field_validator("thinking", mode="before")
    @classmethod
    def _valid_thinking(cls, value: Any) -> Any:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value in _THINKING_EFFORTS:
            return value
        raise ValueError(
            "thinking must be a boolean or one of: "
            "minimal, low, medium, high, xhigh, max"
        )

    @field_validator("show_thinking", mode="before")
    @classmethod
    def _strict_show_thinking(cls, value: Any) -> Any:
        if not isinstance(value, bool):
            raise ValueError("show_thinking must be a boolean")
        return value

    @field_validator("thinking_summary", mode="before")
    @classmethod
    def _strict_thinking_summary(cls, value: Any) -> Any:
        if value is not None and not isinstance(value, bool):
            raise ValueError("thinking_summary must be a boolean or null")
        return value

class FlowControlConfig(BaseModel):
    """出站分片配置（SDK 负责实际分片）。"""

    model_config = ConfigDict(extra="forbid")

    command_line_byte_budget: int = Field(default=461, gt=0)
    max_chunk_content_length: int = Field(default=400, gt=0)
    chunk_sentence_mode: bool = True
    chunk_delays: dict[str, float] = Field(
        default_factory=lambda: {"tellraw": 0.05, "scriptevent": 0.05}
    )


class WebSocketConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ping_interval: int = 30
    ping_timeout: int = 15
    close_timeout: int = 5
    max_size: int = 10 * 1024 * 1024
    max_queue: int = 32


class StorageConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversations_dir: Path = Path("data/conversations_v2")
    tokens_file: Path = Path("data/tokens.json")
    # 广播策略的落盘位置（``{"all": bool, "players": [...]}``）。
    broadcast_file: Path = Path("data/broadcast.json")


SUPPORTED_COMMAND_TYPES = frozenset(
    {
        "login",
        "chat",
        "conversation",
        "conversation.new",
        "conversation.clear",
        "conversation.resume",
        "conversation.list",
        "switch_model",
        "stop",
        "broadcast",
        "help",
    }
)


class CommandNode(BaseModel):
    """One node in the hierarchical in-game command tree.

    The dictionary key that holds a node is a stable identity and never takes
    part in matching; only ``aliases`` do.  A node either carries a command
    ``type`` (a leaf action) or children (a namespace), or both.
    """

    model_config = ConfigDict(extra="forbid")

    aliases: list[str] = Field(min_length=1)
    type: str | None = None
    description: str = ""
    usage: str | None = None
    children: dict[str, CommandNode] = Field(default_factory=dict)

    @field_validator("aliases")
    @classmethod
    def _valid_aliases(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for alias in value:
            token = alias.strip()
            if not token or len(token.split()) != 1:
                raise ValueError("each alias must be a non-empty single token")
            cleaned.append(token)
        return cleaned

    @model_validator(mode="after")
    def _needs_type_or_children(self) -> CommandNode:
        if self.type is None and not self.children:
            raise ValueError("command node needs a type or children")
        return self


CommandNode.model_rebuild()


def _default_command_tree() -> dict[str, CommandNode]:
    return {
        "login": CommandNode(
            aliases=["#登录"],
            type="login",
            description="登录服务器",
            usage="<密码>",
        ),
        "ai": CommandNode(
            aliases=["AI", "Assistant"],
            type="chat",
            description="与 AI 对话",
            usage="<内容>",
            children={
                "chat": CommandNode(
                    aliases=["聊天", "chat", "聊"],
                    type="chat",
                    description="与 AI 对话",
                    usage="<内容>",
                ),
                "conversation": CommandNode(
                    aliases=["对话", "会话", "conversation", "conv"],
                    type="conversation",
                    description="管理对话",
                    usage="<new|clear|resume|list>",
                    children={
                        "new": CommandNode(
                            aliases=["new", "新建", "新"],
                            type="conversation.new",
                            description="新建对话",
                        ),
                        "clear": CommandNode(
                            aliases=["clear", "清空", "清除"],
                            type="conversation.clear",
                            description="清空当前对话",
                        ),
                        "resume": CommandNode(
                            aliases=["resume", "恢复", "切换", "switch"],
                            type="conversation.resume",
                            description="恢复指定对话",
                            usage="<编号>",
                        ),
                        "list": CommandNode(
                            aliases=["list", "列表"],
                            type="conversation.list",
                            description="列出对话",
                        ),
                    },
                ),
            },
        ),
        "model": CommandNode(
            aliases=["切换模型"],
            type="switch_model",
            description="切换 provider 实例",
            usage="<实例名|list>",
        ),
        "stop": CommandNode(
            # 带 ``#`` 前缀：SDK 的命令解析是整词前缀匹配，裸 ``stop`` / ``停止``
            # 会把玩家正常聊天里的这两个词当成命令吞掉。
            aliases=["#stop", "#停止"],
            type="stop",
            description="停止当前正在运行的请求",
        ),
        "broadcast": CommandNode(
            # 与 ``#stop`` 同理带 ``#`` 前缀：裸 ``广播`` 会吞掉正常聊天。
            aliases=["#广播", "#broadcast"],
            type="broadcast",
            description="（管理员）管理 AI 消息广播",
            usage="<状态|全服 on|off|玩家 <名字> on|off|列表|重置>",
        ),
        "help": CommandNode(
            aliases=["帮助"],
            type="help",
            description="显示帮助",
        ),
    }


class MinecraftConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command_tree: dict[str, CommandNode] = Field(
        default_factory=_default_command_tree
    )
    chat_mentions: list[str] = Field(default_factory=lambda: ["@ai", "＠ai"])
    welcome_message_template: str = (
        "-----------\n"
        "成功连接 MCBE AI Agent v{version}\n"
        "连接 ID: {connection_id}...\n"
        "当前模型: {provider}/{model}\n"
        "-----------\n"
        '使用 "{help_command}" 查看可用命令'
    )
    error_prefix: str = "❌ 错误: "
    info_prefix: str = "ℹ "
    success_prefix: str = "✅ "
    error_color: str = "§c"
    info_color: str = "§b"
    success_color: str = "§a"
    agent_color: str = "§a"

    @field_validator("chat_mentions")
    @classmethod
    def _valid_mentions(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for mention in value:
            token = mention.strip()
            if not token:
                raise ValueError("chat_mentions entries must not be blank")
            cleaned.append(token)
        return cleaned


class LoggingFilesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app: str = "app.log"
    websocket_raw: str = "websocket.log"
    websocket_diagnostics: str = "websocket-diagnostics.log"
    llm_raw: str = "llm.log"


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    enable_file_logging: bool = True
    enable_ws_raw_log: bool = False
    enable_ws_diagnostics: bool = False
    enable_llm_raw_log: bool = False
    log_dir: Path = Path("logs")
    files: LoggingFilesConfig = Field(default_factory=LoggingFilesConfig)
    rotation_when: str = "midnight"
    rotation_interval: int = 1
    rotation_backup_count: int = 30


class LogfireConfig(BaseModel):
    """Pydantic Logfire 可观测性配置。

    ``LOGFIRE_TOKEN`` 是敏感值，只从 ``.env`` / 进程环境读取，不写进
    ``config.json``。没有 token 时 ``if-token-present`` 让服务正常启动，只是
    不上传遥测。
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    service_name: str = "mcbe-ai-agent"
    environment: str | None = None
    send_to_logfire: Literal["if-token-present", "always", "never"] = "if-token-present"
    console: bool = False
    send_logs: bool = True
    capture_content: bool = False
    capture_http_bodies: bool = False
    base_url: str | None = None
    # 本地审计平台：把真实 Agent trace 追加写入 SQLite，供
    # ``tools/audit_viewer.py`` 实时查看。设为 null 关闭；环境变量
    # ``MCBE_AUDIT_DB`` 可临时覆盖路径。
    audit_db: str | None = "data/audit.sqlite3"

    @field_validator("service_name")
    @classmethod
    def _service_name_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("service_name must not be blank")
        return value

    @field_validator("base_url")
    @classmethod
    def _normalize_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().rstrip("/")
        return value or None

    @field_validator("audit_db")
    @classmethod
    def _normalize_audit_db(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class AuthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    jwt_secret: str = Field(
        default="change-me-to-a-random-32-byte-secret", repr=False
    )
    jwt_expiration: int = 1800
    jwt_algorithm: str = "HS256"
    default_password: str = Field(default="123456", repr=False)
    # 管理员玩家名（大小写不敏感）。``dev_mode`` 下所有玩家都是管理员。
    admins: list[str] = Field(default_factory=list)

    @field_validator("admins")
    @classmethod
    def _valid_admins(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for entry in value:
            if not isinstance(entry, str):
                raise ValueError("auth.admins entries must be strings")
            name = entry.strip()
            if not name:
                raise ValueError("auth.admins entries must not be blank")
            folded = name.casefold()
            if folded in seen:
                continue
            seen.add(folded)
            cleaned.append(name)
        return cleaned


class ServerTLSConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    cert_file: str | None = None
    key_file: str | None = None

    @model_validator(mode="after")
    def _require_certificate_files(self) -> ServerTLSConfig:
        if self.enabled:
            missing = [
                name
                for name, path in (("cert_file", self.cert_file), ("key_file", self.key_file))
                if not path or not path.strip()
            ]
            if missing:
                raise ValueError(f"启用 server.tls 时必须填写：{', '.join(missing)}")
        return self


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = "0.0.0.0"
    port: int = Field(default=8080, ge=1, le=65535)
    tls: ServerTLSConfig = Field(default_factory=ServerTLSConfig)


class Settings(BaseModel):
    """应用主配置（由 ``config.json`` 加载）。"""

    model_config = ConfigDict(extra="forbid")

    server: ServerConfig = Field(default_factory=ServerConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    providers: ProvidersConfig = Field(default_factory=_default_providers)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    flow_control: FlowControlConfig = Field(default_factory=FlowControlConfig)
    websocket: WebSocketConfig = Field(default_factory=WebSocketConfig)
    minecraft: MinecraftConfig = Field(default_factory=MinecraftConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    logfire: LogfireConfig = Field(default_factory=LogfireConfig)
    dev_mode: bool = False

    # -- convenience accessors (writable; they edit the nested sections) ------
    @property
    def host(self) -> str:
        return self.server.host

    @host.setter
    def host(self, value: str) -> None:
        self.server.host = value

    @property
    def port(self) -> int:
        return self.server.port

    @port.setter
    def port(self, value: int) -> None:
        self.server.port = value

    @property
    def jwt_secret(self) -> str:
        return self.auth.jwt_secret

    @jwt_secret.setter
    def jwt_secret(self, value: str) -> None:
        self.auth.jwt_secret = value

    @property
    def jwt_expiration(self) -> int:
        return self.auth.jwt_expiration

    @jwt_expiration.setter
    def jwt_expiration(self, value: int) -> None:
        self.auth.jwt_expiration = value

    @property
    def jwt_algorithm(self) -> str:
        return self.auth.jwt_algorithm

    @jwt_algorithm.setter
    def jwt_algorithm(self, value: str) -> None:
        self.auth.jwt_algorithm = value

    @property
    def default_password(self) -> str:
        return self.auth.default_password

    @default_password.setter
    def default_password(self, value: str) -> None:
        self.auth.default_password = value

    @property
    def default_provider(self) -> str:
        return self.providers.default

    def provider(self, name: str | None = None) -> ProviderConfig:
        return self.providers.get(name)

    def request_timeout_for(self, name: str | None = None) -> float:
        return self.provider(name).timeout or self.agent.request_timeout

    def provider_label(self, name: str | None = None) -> tuple[str, str]:
        key = name or self.providers.default
        return key, self.providers.get(key).model


# ---------------------------------------------------------------------------
# 加载
# ---------------------------------------------------------------------------


def load_settings(path: Path = CONFIG_FILE) -> Settings:
    """读取并校验 ``config.json``；``${VAR}`` 从 ``.env`` / 环境变量解析。

    provider 的 ``api_key`` 引用到空值（缺失或空字符串）时不阻塞启动：该实例的
    ``api_key`` 为 ``None``，并通过 ``providers.missing_api_keys()`` 暴露，供 CLI
    警告与 ``test-provider`` 提示。其他位置的 ``${VAR}`` 仍然严格解析。
    """

    if not path.exists():
        raise FileNotFoundError(
            f"{path} is required. Run `python cli.py init` or copy "
            "`config.example.json` to `config.json`."
        )
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("config.json root must be an object")
    env = _secret_environment()
    missing_keys = _drop_blank_provider_keys(raw, env)
    try:
        resolved = _resolve_env_refs(raw, env)
        settings = Settings.model_validate(resolved)
    except Exception as exc:
        raise ValueError(
            "config.json is invalid:\n"
            f"  {exc}\n"
            "提示：\"providers\" 每个实例都要显式声明 \"protocol\"，例如\n"
            '  "main": {"protocol": "openai-chat-completions", "model": "...", '
            '"api_key": "${OPENAI_API_KEY}", "base_url": null, "timeout": 60, '
            '"context_window": 128000}\n'
            "游戏内命令使用层级 \"minecraft.command_tree\"（节点含 "
            "\"aliases\" / \"type\" / \"children\"）加 \"minecraft.chat_mentions\"，"
            "旧的扁平 \"minecraft.commands\" 不再接受。"
        ) from exc
    settings.providers.record_missing_api_keys(missing_keys)
    return settings


@lru_cache
def get_settings() -> Settings:
    return load_settings()
