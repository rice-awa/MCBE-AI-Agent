"""Wiki 客户端与工具的离线测试（httpx.MockTransport，不联网）。"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from config.settings import Settings
from services.agent.contracts import SnapshotBinding
from services.agent.tools import AgentDeps
from services.agent.tools_wiki import wiki_get_page, wiki_search
from services.agent.wiki import HttpWikiGateway


def make_settings() -> Settings:
    return Settings(dev_mode=True)


def make_deps(gateway: HttpWikiGateway) -> SimpleNamespace:
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        snapshots=SnapshotBinding(),
        world=SnapshotBinding(),  # type: ignore[arg-type]
        wiki=gateway,
    )
    return SimpleNamespace(deps=deps)


async def with_gateway(handler, call):
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        gateway = HttpWikiGateway(make_settings(), client=client)
        return await call(gateway)


def search_handler(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/api/search"
    assert request.url.params["q"] == "信标"
    assert request.url.params["limit"] == "3"
    return httpx.Response(
        200,
        json={
            "success": True,
            "data": {
                "results": [
                    {
                        "title": "信标",
                        "url": "https://zh.minecraft.wiki/w/信标",
                        "namespace": "Main",
                        "snippet": "x" * 300,
                    }
                ]
            },
        },
    )


@pytest.mark.asyncio
async def test_search_success_trims_snippet() -> None:
    async def call(gateway: HttpWikiGateway):
        return await gateway.search("信标", limit=3)

    result = await with_gateway(search_handler, call)
    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["results"][0]["title"] == "信标"
    assert len(result["results"][0]["snippet"]) == 200


@pytest.mark.asyncio
async def test_search_empty_and_failure() -> None:
    def empty_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": {"results": []}})

    async def call(gateway: HttpWikiGateway):
        return await gateway.search("不存在", limit=5)

    result = await with_gateway(empty_handler, call)
    assert result["ok"] is True
    assert result["results"] == []
    assert "未找到" in result["message"]

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"success": False, "error": {"code": "UPSTREAM", "message": "上游失败"}},
        )

    result = await with_gateway(error_handler, call)
    assert result["ok"] is False
    assert result["status"] == "failed"
    assert result["message"] == "上游失败"


@pytest.mark.asyncio
async def test_search_http_error_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async def call(gateway: HttpWikiGateway):
        return await gateway.search("信标", limit=5)

    result = await with_gateway(handler, call)
    assert result["status"] == "unavailable"


def page_handler(request: httpx.Request) -> httpx.Response:
    assert request.url.path.startswith("/api/page/")
    return httpx.Response(
        200,
        json={
            "success": True,
            "data": {
                "page": {
                    "pageName": "信标",
                    "url": "https://zh.minecraft.wiki/w/信标",
                    "content": {"wikitext": "0123456789", "markdown": "md"},
                    "meta": {"wordCount": 10},
                }
            },
        },
    )


@pytest.mark.asyncio
async def test_get_page_returns_chunk_and_next_offset() -> None:
    async def call(gateway: HttpWikiGateway):
        return await gateway.get_page("信标", format="wikitext", offset=2, max_chars=500)

    result = await with_gateway(page_handler, call)
    assert result["status"] == "ok"
    assert result["total_chars"] == 10
    assert result["offset"] == 2
    assert result["content"] == "23456789"
    assert result["next_offset"] is None


@pytest.mark.asyncio
async def test_get_page_offset_beyond_end() -> None:
    async def call(gateway: HttpWikiGateway):
        return await gateway.get_page("信标", format="wikitext", offset=99, max_chars=500)

    result = await with_gateway(page_handler, call)
    assert result["content"] == ""
    assert result["next_offset"] is None


@pytest.mark.asyncio
async def test_get_page_clamps_max_chars_and_falls_back_format() -> None:
    long_text = "a" * 20000

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["format"] == "wikitext"
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "page": {
                        "pageName": "长页面",
                        "content": {"wikitext": long_text},
                    }
                },
            },
        )

    async def call(gateway: HttpWikiGateway):
        return await gateway.get_page("长页面", format="html", offset=0, max_chars=99999)

    result = await with_gateway(handler, call)
    assert len(result["content"]) == make_settings().agent.wiki_max_chars
    assert result["next_offset"] == make_settings().agent.wiki_max_chars


@pytest.mark.asyncio
async def test_get_page_reports_fallback_format_when_requested_content_missing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "page": {
                        "pageName": "信标",
                        "content": {"wikitext": "wiki text"},
                    }
                },
            },
        )

    async def call(gateway: HttpWikiGateway):
        return await gateway.get_page("信标", format="markdown", offset=0, max_chars=500)

    result = await with_gateway(handler, call)
    assert result["format"] == "wikitext"
    assert result["content"] == "wiki text"


@pytest.mark.asyncio
async def test_get_page_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "success": False,
                "error": {"code": "PAGE_NOT_FOUND", "message": "not found"},
            },
        )

    async def call(gateway: HttpWikiGateway):
        return await gateway.get_page("不存在", format="wikitext", offset=0, max_chars=500)

    result = await with_gateway(handler, call)
    assert result["status"] == "failed"
    assert result["error_code"] == "PAGE_NOT_FOUND"


@pytest.mark.asyncio
async def test_tool_input_validation() -> None:
    async def call(gateway: HttpWikiGateway):
        deps = make_deps(gateway)
        empty_search = await wiki_search(deps, "   ")
        empty_page = await wiki_get_page(deps, "  ")
        return empty_search, empty_page

    async def fake(gateway: HttpWikiGateway):
        return await call(gateway)

    search_result, page_result = await with_gateway(page_handler, fake)
    assert search_result["status"] == "not_executed"
    assert page_result["status"] == "not_executed"
