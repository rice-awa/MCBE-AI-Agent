"""本地审计平台：把 Pydantic AI / Logfire span 落到 SQLite 并提供实时 Web UI。

模块划分::

- ``store``: SQLite 存储（requests / spans / events），跨进程可读。
- ``span_mapping``: ``ReadableSpan`` -> 审计记录（请求字段 / span 字段）。
- ``exporter``: OpenTelemetry ``SpanExporter`` 与 ``BatchSpanProcessor`` 工厂。
- ``server``: 本地 HTTP API + SSE + 单页前端。

入口是 ``tools/audit_viewer.py``。
"""

from __future__ import annotations

from tools.audit.store import AuditStore

__all__ = ["AuditStore"]
