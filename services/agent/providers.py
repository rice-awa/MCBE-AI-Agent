"""按实例缓存四种协议的模型，统一通过 Pydantic AI 请求思考。

协议决定 Model，模型 ID 决定 OpenAI 兼容服务的适配器。实例名只用于标识，
不参与模型识别。Registry 只关闭自己创建的 HTTP 客户端。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from dataclasses import dataclass
from typing import Any

import httpx2
from pydantic_ai import ModelSettings
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings, OpenAIResponsesModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.deepseek import DeepSeekProvider
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

from config.settings import ProviderConfig, Settings
from services.agent.gateway_retry import install_access_hook, install_retry_hooks


def _credential_fingerprint(api_key: str | None) -> str:
    """凭据摘要；只有摘要进入缓存键，原始 key 永不记录。"""

    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()


def _openai_provider(
    name: str, config: ProviderConfig, client: httpx2.AsyncClient
) -> OpenAIProvider | DeepSeekProvider | OpenAICompatibleProvider:
    # 兼容适配器只从「组织/模型」识别家族。裸 DeepSeek ID 交给原生适配器判断。
    deepseek = config.vendor == "deepseek" or (
        config.model.startswith("deepseek-")
        and "/" not in config.model
        and (DeepSeekProvider.model_profile(config.model) or {}).get("supports_thinking", False)
    )
    if config.base_url and config.vendor is None and (
        "/" in config.model or (deepseek and not config.api_key)
    ):
        # 自定义网关只用本实例的密钥，不因模型名隐式读取厂商环境变量。
        gateway = OpenAICompatibleProvider(
            f"compatible/{name}",
            api_key=config.api_key,
            base_url=config.base_url,
            http_client=client,
        )
        return DeepSeekProvider(openai_client=gateway.client) if deepseek else gateway

    provider = DeepSeekProvider if deepseek else OpenAIProvider
    return provider(api_key=config.api_key, base_url=config.base_url, http_client=client)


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
            model = self._build_model(name, config, client)
        except Exception:
            # 构造失败时只回收本次创建的客户端。
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(client.aclose())
            raise

        self._cache[key] = _CachedModel(model=model, client=client)
        return model

    @staticmethod
    def _build_model(name: str, config: ProviderConfig, client: httpx2.AsyncClient) -> Model:
        install_access_hook(client)
        if config.is_openai_compatible:
            provider = _openai_provider(name, config, client)
            provider.client.max_retries = 2
            install_retry_hooks(client, name)
            if config.protocol == "openai-responses":
                return OpenAIResponsesModel(config.model, provider=provider)
            return OpenAIChatModel(config.model, provider=provider)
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
        # Chat 和 Responses 都只用本地历史，不依赖服务端存储。
        settings = ModelSettings()
        if config.is_openai_compatible:
            openai_settings = OpenAIChatModelSettings(openai_store=False)
            if (
                config.protocol == "openai-responses"
                and config.model == "gpt-6.3-astra"
                and config.base_url
            ):
                # 网关可按固定键路由相同前缀；不要按玩家、会话或请求拆分缓存。
                openai_settings["openai_prompt_cache_key"] = "mcbe-ai-agent:gpt-6.3-astra"
            settings = openai_settings
        timeout = self._settings.request_timeout_for(provider_name)
        settings["timeout"] = timeout
        # 非流式探测与摘要保留请求总期限；聊天在 run_agent 中换成首事件期限。
        settings["request_timeout"] = timeout
        thinking = self._settings.thinking_for(provider_name)
        if thinking is not None:
            settings["thinking"] = thinking
        summary = self._settings.agent.thinking_summary
        if summary is not None:
            settings["thinking_summary"] = summary
        return settings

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
