"""显式四协议 Model registry。

实例名只是身份，不参与端点或协议推断。第三方服务通过 ``base_url`` 与显式
``protocol`` 接入。所有 Model 都由本模块构造，缓存键包含实例、协议、模型、
有效 base_url、timeout、vendor 与凭据摘要；只由本模块关闭自己创建的 HTTP 客户端。

``vendor`` 是显式的模型语义开关：OpenAI 兼容协议下设置 ``vendor="deepseek"``
时用 ``DeepSeekProvider`` 构造，由 provider 提供 DeepSeek 的思考字段与回传规则；
不再按实例名或 ``base_url`` 猜测。

Pydantic AI 2.77 的 ``GoogleProvider`` 只支持 Gemini API（``vertexai`` 参数已不存在），
需要 Vertex 时应在 Provider 层另行显式接入，而不是在这里按实例名猜测。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from dataclasses import dataclass
from typing import Any, cast

import httpx2
from pydantic_ai import ModelSettings
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.deepseek import DeepSeekProvider
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.openai import OpenAIProvider

from config.settings import ProviderConfig, Settings

_OPENAI_PROTOCOLS = frozenset({"openai-chat-completions", "openai-responses"})


def _credential_fingerprint(api_key: str | None) -> str:
    """凭据摘要；只有摘要进入缓存键，原始 key 永不记录。"""

    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()


def _openai_provider(
    config: ProviderConfig, client: httpx2.AsyncClient
) -> OpenAIProvider | DeepSeekProvider:
    """OpenAI 兼容 provider；``vendor="deepseek"`` 时改用 DeepSeek 语义。"""

    if config.vendor == "deepseek":
        return DeepSeekProvider(
            api_key=config.api_key,
            base_url=config.base_url,
            http_client=client,
        )
    return OpenAIProvider(
        api_key=config.api_key,
        base_url=config.base_url,
        http_client=client,
    )


@dataclass
class _CachedModel:
    model: Model
    client: httpx2.AsyncClient


class ModelRegistry:
    """按 ``providers.<instance>`` 构造并缓存 Pydantic AI Model。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._cache: dict[tuple[Any, ...], _CachedModel] = {}
        self._closed = False
        self._shutdown_lock = asyncio.Lock()

    # -- 配置访问 ---------------------------------------------------------
    def provider_config(self, provider_name: str | None = None) -> ProviderConfig:
        return self._settings.provider(provider_name)

    def protocol_for(self, provider_name: str | None = None) -> str:
        return self.provider_config(provider_name).protocol

    def cache_key(self, provider_name: str | None = None) -> tuple[Any, ...]:
        """公开缓存键，便于测试断言；凭据只以 SHA-256 摘要出现。"""

        name = provider_name or self._settings.providers.default
        config = self.provider_config(name)
        return (
            name,
            config.protocol,
            config.model,
            config.base_url or "",
            self._settings.request_timeout_for(name),
            config.vendor or "",
            _credential_fingerprint(config.api_key),
        )

    # -- 构造 -------------------------------------------------------------
    def get_model(self, provider_name: str | None = None) -> Model:
        if self._closed:
            raise RuntimeError("ModelRegistry has been shut down")

        name = provider_name or self._settings.providers.default
        key = self.cache_key(name)
        cached = self._cache.get(key)
        if cached is not None:
            return cached.model

        config = self.provider_config(name)
        client = httpx2.AsyncClient(timeout=self._settings.request_timeout_for(name))
        try:
            model = self._build_model(config, client)
        except Exception:
            # 构造失败时只回收本次创建的客户端。
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(client.aclose())
            raise

        self._cache[key] = _CachedModel(model=model, client=client)
        return model

    @staticmethod
    def _build_model(config: ProviderConfig, client: httpx2.AsyncClient) -> Model:
        if config.protocol == "openai-chat-completions":
            return OpenAIChatModel(
                config.model,
                provider=_openai_provider(config, client),
            )
        if config.protocol == "openai-responses":
            return OpenAIResponsesModel(
                config.model,
                provider=_openai_provider(config, client),
            )
        if config.protocol == "anthropic-messages":
            anthropic_provider = AnthropicProvider(
                api_key=config.api_key,
                base_url=config.base_url,
                http_client=client,
            )
            return AnthropicModel(config.model, provider=anthropic_provider)
        if config.protocol == "google-generate-content":
            google_provider = GoogleProvider(
                api_key=config.api_key,
                base_url=config.base_url,
                http_client=client,
            )
            return GoogleModel(config.model, provider=google_provider)
        # ProviderConfig.protocol 已经是 Literal；这里防御历史/手写对象。
        raise ValueError(f"unsupported provider protocol {config.protocol!r}")

    # -- 运行设置 ---------------------------------------------------------
    def model_settings(self, provider_name: str | None = None) -> ModelSettings:
        """每轮的 ModelSettings；不含服务端 conversation / previous_response_id。"""

        config = self.provider_config(provider_name)
        settings: dict[str, Any] = {
            "request_timeout": self._settings.request_timeout_for(provider_name),
            # 统一抽象：布尔值交给 provider 默认强度，字符串指定强度。
            "thinking": self._settings.agent.thinking,
        }
        # ``thinking_summary`` 是模型请求开关，与交付层的 ``show_thinking`` 无关；
        # 只有显式配置时才写入，避免覆盖 provider 默认值。
        if self._settings.agent.thinking_summary is not None:
            settings["thinking_summary"] = self._settings.agent.thinking_summary
        if config.protocol in _OPENAI_PROTOCOLS:
            # 不依赖 OpenAI 服务端存储的响应链，历史始终由本地完整传回。
            settings["openai_store"] = False
        return cast(ModelSettings, settings)

    # -- 生命周期 ---------------------------------------------------------
    async def shutdown(self) -> None:
        """关闭本 registry 创建的所有 HTTP 客户端；重复调用安全。"""

        async with self._shutdown_lock:
            self._closed = True
            entries = list(self._cache.values())
            self._cache.clear()
            if not entries:
                return
            # 关闭失败不应阻止其他客户端关闭，也不把异常细节写进日志。
            await asyncio.gather(
                *(entry.client.aclose() for entry in entries),
                return_exceptions=True,
            )

    async def __aenter__(self) -> ModelRegistry:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.shutdown()
