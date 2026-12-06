"""Wiki 能力适配器。

Wiki 内容来自外部服务，可能与当前游戏版本不一致。工具层只负责检索和分页，
不在本模块做摘要或全页缓存；``offset``/``max_chars`` 控制每次返回的上下文量。
"""

from __future__ import annotations

from urllib.parse import quote

import httpx

from config.settings import Settings

_FORMATS = frozenset({"wikitext", "markdown"})
_MIN_CHARS = 500
_SNIPPET_LIMIT = 200


def _error_parts(payload: object) -> tuple[str, str]:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            message = error.get("message")
            return (
                code if isinstance(code, str) else "",
                message if isinstance(message, str) else "",
            )
    return "", ""


def _failure(status: str, message: str, **extra: object) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": False,
        "status": status,
        "message": message,
    }
    result.update(extra)
    return result


class HttpWikiGateway:
    """Minecraft Wiki HTTP API 客户端。"""

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base = settings.agent.wiki_base_url.rstrip("/")
        self._max_chars = settings.agent.wiki_max_chars
        self._owned_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=settings.agent.wiki_timeout_seconds
        )

    async def search(self, query: str, *, limit: int) -> dict[str, object]:
        try:
            response = await self._client.get(
                f"{self._base}/api/search",
                params={"q": query, "limit": limit},
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # noqa: BLE001 - 外部服务异常转为结构化结果
            return _failure(
                "unavailable",
                f"Wiki 搜索服务不可用（{type(exc).__name__}）。",
                query=query,
            )

        if not isinstance(payload, dict) or payload.get("success") is not True:
            _, message = _error_parts(payload)
            return _failure(
                "failed",
                message or "Wiki 搜索失败。",
                query=query,
            )

        data = payload.get("data")
        raw_results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(raw_results, list):
            return _failure(
                "failed",
                "Wiki 搜索返回了无法识别的数据。",
                query=query,
            )

        results: list[dict[str, object]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            url = item.get("url")
            namespace = item.get("namespace")
            snippet = item.get("snippet")
            results.append(
                {
                    "title": title if isinstance(title, str) else "",
                    "url": url if isinstance(url, str) else "",
                    "namespace": namespace if isinstance(namespace, str) else "",
                    "snippet": (
                        snippet[:_SNIPPET_LIMIT].replace("\n", " ")
                        if isinstance(snippet, str)
                        else ""
                    ),
                }
            )

        return {
            "ok": True,
            "status": "ok",
            "query": query,
            "results": results,
            "message": "" if results else f"未找到与 {query} 相关的页面。",
        }

    async def get_page(
        self,
        page_name: str,
        *,
        format: str,
        offset: int,
        max_chars: int,
    ) -> dict[str, object]:
        fmt = format if format in _FORMATS else "wikitext"
        start = max(0, offset)
        budget = max(_MIN_CHARS, min(max_chars, self._max_chars))
        encoded = quote(page_name, safe="")

        try:
            response = await self._client.get(
                f"{self._base}/api/page/{encoded}",
                params={"format": fmt},
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # noqa: BLE001
            return _failure(
                "unavailable",
                f"Wiki 页面服务不可用（{type(exc).__name__}）。",
                page_name=page_name,
            )

        if not isinstance(payload, dict) or payload.get("success") is not True:
            code, message = _error_parts(payload)
            if code == "PAGE_NOT_FOUND":
                return _failure(
                    "failed",
                    f"页面 {page_name} 不存在，可先使用 wiki_search 搜索正确名称。",
                    page_name=page_name,
                    error_code=code,
                )
            return _failure(
                "failed",
                message or "Wiki 页面获取失败。",
                page_name=page_name,
                error_code=code,
            )

        data = payload.get("data")
        page = data.get("page") if isinstance(data, dict) else None
        if not isinstance(page, dict):
            return _failure(
                "failed",
                "Wiki 页面返回了无法识别的数据。",
                page_name=page_name,
            )

        content = page.get("content")
        content_map = content if isinstance(content, dict) else {}
        served_format = fmt
        raw_text = content_map.get(fmt)
        if not isinstance(raw_text, str):
            served_format = "wikitext" if isinstance(content_map.get("wikitext"), str) else "markdown"
            raw_text = content_map.get(served_format)
        text = raw_text if isinstance(raw_text, str) else ""
        total = len(text)
        chunk = text[start : start + budget]
        next_offset = start + len(chunk) if start + len(chunk) < total else None

        title = page.get("title") or page.get("pageName") or page_name
        url = page.get("url")

        return {
            "ok": True,
            "status": "ok",
            "page_name": page.get("pageName") or page_name,
            "title": title,
            "url": url if isinstance(url, str) else "",
            "format": served_format,
            "total_chars": total,
            "offset": start,
            "max_chars": budget,
            "content": chunk,
            "next_offset": next_offset,
            "message": "" if chunk else "该偏移位置没有更多内容。",
        }

    async def aclose(self) -> None:
        if self._owned_client:
            await self._client.aclose()


class UnavailableWikiGateway:
    """未配置 Wiki 时的占位实现。"""

    async def search(self, query: str, *, limit: int) -> dict[str, object]:
        return _failure(
            "unavailable",
            "Wiki 能力尚未就绪。",
            query=query,
        )

    async def get_page(
        self,
        page_name: str,
        *,
        format: str,
        offset: int,
        max_chars: int,
    ) -> dict[str, object]:
        return _failure(
            "unavailable",
            "Wiki 能力尚未就绪。",
            page_name=page_name,
        )

    async def aclose(self) -> None:
        return None


__all__ = ["HttpWikiGateway", "UnavailableWikiGateway"]
