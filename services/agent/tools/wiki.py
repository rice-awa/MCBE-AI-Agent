"""Minecraft Wiki 工具。

``wiki_search`` 搜索页面，``wiki_get_page`` 按 ``offset`` 分页读取页面内容；
搜索失败或页面不存在会在结构化结果里说明。
"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.tools.deps import AgentDeps

_FORMATS = frozenset({"wikitext", "markdown"})


def _not_executed(message: str, **extra: object) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": False,
        "status": "not_executed",
        "message": message,
    }
    result.update(extra)
    return result


def _failed(message: str, **extra: object) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": False,
        "status": "failed",
        "message": message,
    }
    result.update(extra)
    return result


async def wiki_search(
    ctx: RunContext[AgentDeps],
    query: str,
    limit: int = 5,
) -> dict[str, object]:
    """搜索 Minecraft 中文 Wiki。

    Args:
        query: 1-3 个游戏名词，例如「信标 激活」。
        limit: 返回条数，1-20，默认 5。

    Wiki 是外部资料，可能与当前游戏版本不一致；引用时请保留标题或 URL。
    """

    text = query.strip()
    if not text:
        return _not_executed("搜索关键词不能为空。", query=query)
    count = max(1, min(limit, 20))
    try:
        return await ctx.deps.wiki.search(text, limit=count)
    except Exception as exc:  # noqa: BLE001 - 外部服务异常转为结构化结果
        return _failed(
            f"Wiki 搜索异常（{type(exc).__name__}）。",
            query=text,
        )


async def wiki_get_page(
    ctx: RunContext[AgentDeps],
    page_name: str,
    format: str = "wikitext",
    offset: int = 0,
    max_chars: int = 4000,
) -> dict[str, object]:
    """读取 Minecraft 中文 Wiki 页面，支持分页。

    Args:
        page_name: 页面名称，支持中文。
        format: ``wikitext``（默认）或 ``markdown``。
        offset: 从第几个字符开始，默认 0。
        max_chars: 本次最多返回多少字符；宿主会限制上限。

    返回 ``total_chars`` 与 ``next_offset``；``next_offset`` 非空时可用它继续读取。
    """

    name = page_name.strip()
    if not name:
        return _not_executed("页面名称不能为空。", page_name=page_name)
    fmt = format if format in _FORMATS else "wikitext"
    start = max(0, offset)
    budget = max(500, max_chars)
    try:
        return await ctx.deps.wiki.get_page(
            name,
            format=fmt,
            offset=start,
            max_chars=budget,
        )
    except Exception as exc:  # noqa: BLE001
        return _failed(
            f"Wiki 页面获取异常（{type(exc).__name__}）。",
            page_name=name,
        )


__all__ = ["wiki_get_page", "wiki_search"]
