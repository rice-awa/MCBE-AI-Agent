# Wiki 工具：搜索与分页取页

## Goal

把旧 5 个 `mcwiki_*` 工具压缩为 2 个：搜索与分页取页。删除 health/exists/namespaces，
不把 `use_cache`/`pretty` 暴露给模型。

## Requirements

- R1 新增 `services/agent/wiki.py`：
  - `HttpWikiGateway(settings)`：持有 `httpx.AsyncClient`，提供 `search()`、`get_page()`、`aclose()`。
  - `UnavailableWikiGateway`：未配置/未绑定时返回 `unavailable`。
  - 错误映射：HTTP/网络错误 → `unavailable`；`success:false` 且 `PAGE_NOT_FOUND` → `failed`
    （message 提示用搜索）；参数非法 → `not_executed`。
- R2 新增 `services/agent/tools_wiki.py`：
  - `async def wiki_search(ctx, query: str, limit: int = 5) -> dict`
    - `limit` 1..20；空 query → `not_executed`；snippet 截断 200 字符。
  - `async def wiki_get_page(ctx, page_name: str, format: str = "wikitext",
    offset: int = 0, max_chars: int = 4000) -> dict`
    - `format` 只接受 `wikitext`/`markdown`，其他回退 `wikitext`；
    - `max_chars` 500..`settings.agent.wiki_max_chars`；
    - 返回 `title/url/total_chars/content/next_offset`；`offset` 越界返回空内容。
- R3 测试 `tests/test_wiki_tools.py`：
  - 用 `httpx.MockTransport`，禁止真实联网；
  - 覆盖搜索成功/空结果/API 失败、取页成功/截断/翻页/页面不存在/格式回退。
- R4 不修改共享基座文件；`AgentDeps.wiki` 与 `WikiGateway` 由主代理提供。
  子代理可先按设计签名实现，若基座尚未落地则等待/按契约写测试桩。

## Acceptance Criteria

- [ ] 两个工具注册后能返回结构化搜索结果与分页页面内容。
- [ ] API 不可用、页面不存在、非法参数都有明确 status，不抛异常给模型。
- [ ] 没有 health/exists/namespaces 工具。
- [ ] `pytest tests/test_wiki_tools.py` 通过且不访问真实网络。

## Constraints

- 不新增配置读取路径；使用 `settings.agent.wiki_base_url`、`wiki_timeout_seconds`、
  `wiki_max_chars`（由主代理加入）。
- 不在工具层做全页缓存或摘要；分页由 `offset`/`max_chars` 完成。
- 不恢复旧的文本拼接风格；返回结构化 dict。
