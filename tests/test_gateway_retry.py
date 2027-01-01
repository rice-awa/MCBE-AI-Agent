"""真实 run_agent → Pydantic AI → OpenAI SDK，只替换 HTTP 传输。"""

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import httpx2
import pytest
from pydantic_ai import Agent

from config.settings import Settings
from services.agent.agent_core import AgentDeps, RunOutcome, run_agent
from services.agent.providers import ModelRegistry

CHAT = "openai-chat-completions"
RESPONSES = "openai-responses"
TEXT = b'data: {"id":"chatcmpl-a","created":1,"model":"gpt-4o","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"role":"assistant","content":"ok"}}]}\n\n'


class Gateway:
    def __init__(self, reply: Callable[[int], httpx2.Response]) -> None:
        self.reply = reply
        self.requests: list[httpx2.Request] = []
        self.retries: list[Mapping[str, Any]] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.reply(len(self.requests))

    def audit(self, event: str, payload: Mapping[str, Any]) -> None:
        if event == "step.model_retry":
            self.retries.append(payload)

    async def run(self, protocol: str = CHAT, timeout: float = 5, *,
                  allowed: Callable[[], bool] | None = None) -> RunOutcome:
        settings = Settings.model_validate(
            {
                "providers": {
                    "main": {
                        "protocol": protocol,
                        "model": "gpt-4o",
                        "api_key": "offline",
                        "base_url": "https://gateway.invalid/v1",
                        "timeout": timeout,
                    }
                }
            }
        )
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle)) as client:
            model = ModelRegistry._build_model("main", settings.provider(), client)
            return await run_agent(
                Agent(deps_type=AgentDeps),
                model=model,
                model_settings=ModelRegistry(settings).model_settings(),
                prompt="hello",
                history=[],
                settings=settings,
                sink=None,
                deps=AgentDeps(uuid4(), "Alex", Mock(), Mock(), Mock()),
                player_name="Alex",
                response_id="run-a",
                provider_name="main",
                audit=self.audit,
                request_limit=1,
                model_allowed=allowed,
            )


async def test_responses_long_retry_hints_use_sdk_backoff_and_stop_after_two() -> None:
    gateway = Gateway(
        lambda n: httpx2.Response(
            [502, 503, 504][min(n, 3) - 1],
            headers={"Retry-After": "60", "retry-after-ms": "60000"},
        )
    )
    outcome = await gateway.run(RESPONSES)
    assert outcome.error_code == "LLM_ERROR", outcome
    assert [r.url.path for r in gateway.requests] == ["/v1/responses"] * 3
    assert [(e["provider"], e["status_code"], e["retry_count"]) for e in gateway.retries] == [
        ("main", 502, 1),
        ("main", 503, 2),
    ]
    assert all(set(e) == {"provider", "status_code", "retry_count", "t0"} for e in gateway.retries)


async def test_chat_retry_succeeds_in_one_model_request() -> None:
    gateway = Gateway(
        lambda n: (
            httpx2.Response(504, headers={"retry-after": "60"})
            if n == 1
            else httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=TEXT + b"data: [DONE]\n\n",
            )
        )
    )
    outcome = await gateway.run()
    assert outcome.success and outcome.text == "ok", outcome
    assert [r.url.path for r in gateway.requests] == ["/v1/chat/completions"] * 2
    assert [e["status_code"] for e in gateway.retries] == [504]


@pytest.mark.parametrize("status", [400, 401, 403])
async def test_client_error_never_retries(status: int) -> None:
    gateway = Gateway(lambda _: httpx2.Response(status, headers={"x-should-retry": "true"}))
    assert (await gateway.run()).error_code == "LLM_ERROR"
    assert len(gateway.requests) == 1 and not gateway.retries


async def test_rate_limit_beyond_deadline_does_not_retry_early() -> None:
    gateway = Gateway(lambda _: httpx2.Response(429, headers={"retry-after": "60"}))
    outcome = await gateway.run(RESPONSES, timeout=0.8)
    # SDK 可直接拒绝超出剩余预算的等待，或由首事件时限取消。
    assert outcome.error_code in {"LLM_ERROR", "REQUEST_TIMEOUT"}, outcome
    assert len(gateway.requests) == 1 and not gateway.retries


async def test_gateway_backoff_uses_original_first_event_deadline() -> None:
    gateway = Gateway(lambda _: httpx2.Response(502))
    outcome = await gateway.run(RESPONSES, timeout=0.2)
    assert outcome.error_code == "REQUEST_TIMEOUT", outcome
    assert len(gateway.requests) == 1 and not gateway.retries


async def test_cancel_during_backoff_does_not_report_a_retry() -> None:
    received = asyncio.Event()

    def reply(_: int) -> httpx2.Response:
        received.set()
        return httpx2.Response(502)

    gateway = Gateway(reply)
    task = asyncio.create_task(gateway.run())
    await asyncio.wait_for(received.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(gateway.requests) == 1 and not gateway.retries


async def test_broken_stream_is_not_replayed() -> None:
    class BrokenStream(httpx2.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield TEXT
            raise httpx2.ReadError("disconnected")

    gateway = Gateway(
        lambda _: httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=BrokenStream()
        )
    )
    outcome = await gateway.run()
    assert not outcome.success and outcome.partial_text == "ok", outcome
    assert len(gateway.requests) == 1 and not gateway.retries


async def test_permission_revocation_during_retry_never_reaches_transport() -> None:
    gateway = Gateway(lambda _: httpx2.Response(503))
    outcome = await gateway.run(allowed=lambda: not gateway.requests)
    assert outcome.error_code == "MODEL_PERMISSION_DENIED"
    assert len(gateway.requests) == 1 and not gateway.retries
