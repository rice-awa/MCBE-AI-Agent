"""审计数据的 SQLite 持久化。

设计要点：

- 单文件 SQLite（默认 ``data/audit.sqlite3``），WAL 模式，服务进程写、查看器进程读。
- 三张表：``requests``（一次 Agent run = 一行）、``spans``（trace 树）、
  ``events``（自增变更流，供 SSE 断线续传）。
- 所有写入用一个进程内 ``RLock`` 串行化；连接 ``check_same_thread=False``，
  方便 Logfire 的批处理线程和测试线程共用。
- 超长文本按字符截断，避免单条消息把数据库撑爆。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path("data/audit.sqlite3")

MAX_TEXT_CHARS = 200_000
MAX_ATTRIBUTES_CHARS = 400_000
MAX_EVENT_PAYLOAD_CHARS = 20_000

REQUEST_FIELDS = (
    "trace_id",
    "agent_call_id",
    "player",
    "conversation",
    "provider",
    "model",
    "status",
    "started_at",
    "ended_at",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "error_code",
    "error_message",
    "input_preview",
    "output_text",
    "input_messages_json",
    "system_prompt",
    "tool_call_count",
    "span_count",
    "attributes_json",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL DEFAULT '',
    agent_call_id TEXT,
    player TEXT,
    conversation TEXT,
    provider TEXT,
    model TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    started_at REAL,
    ended_at REAL,
    duration_ms REAL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    error_message TEXT,
    input_preview TEXT,
    output_text TEXT,
    input_messages_json TEXT,
    system_prompt TEXT,
    tool_call_count INTEGER NOT NULL DEFAULT 0,
    span_count INTEGER NOT NULL DEFAULT 0,
    attributes_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    updated_seq INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_requests_started ON requests(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_requests_player ON requests(player);
CREATE INDEX IF NOT EXISTS idx_requests_status ON requests(status);
CREATE INDEX IF NOT EXISTS idx_requests_trace ON requests(trace_id);

CREATE TABLE IF NOT EXISTS spans (
    trace_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    request_id TEXT,
    parent_id TEXT,
    name TEXT NOT NULL,
    kind TEXT,
    scope TEXT,
    operation TEXT,
    status TEXT,
    start_ns INTEGER NOT NULL,
    end_ns INTEGER,
    attributes_json TEXT,
    events_json TEXT,
    PRIMARY KEY (trace_id, span_id)
);
CREATE INDEX IF NOT EXISTS idx_spans_request ON spans(request_id);
CREATE INDEX IF NOT EXISTS idx_spans_trace ON spans(trace_id);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL,
    type TEXT NOT NULL,
    payload_json TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_request ON events(request_id);
"""

# 已是终态的行不能被后到的 ``running`` / ``incomplete`` 覆盖（span 批量导出
# 可能晚于宿主写入的终态）。
_TERMINAL_STATUSES = frozenset({"ok", "error"})


_DEFAULT_REQUEST: dict[str, Any] = {
    "trace_id": "",
    "agent_call_id": None,
    "player": None,
    "conversation": None,
    "provider": None,
    "model": None,
    "status": "running",
    "started_at": None,
    "ended_at": None,
    "duration_ms": None,
    "input_tokens": 0,
    "output_tokens": 0,
    "error_code": None,
    "error_message": None,
    "input_preview": None,
    "output_text": None,
    "input_messages_json": None,
    "system_prompt": None,
    "tool_call_count": 0,
    "span_count": 0,
    "attributes_json": None,
}


def truncate(value: str | None, limit: int = MAX_TEXT_CHARS) -> str | None:
    if value is None:
        return None
    if len(value) <= limit:
        return value
    return value[:limit] + "…[truncated]"


def safe_json(value: Any, *, limit: int = MAX_ATTRIBUTES_CHARS) -> str | None:
    """把任意值转成可存储的 JSON 文本；无法序列化时退回 ``str``。"""

    if value is None:
        return None
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = json.dumps(str(value), ensure_ascii=False)
    return truncate(text, limit)


def parse_json(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class AuditStore:
    """线程安全、进程间共享的审计存储。"""

    def __init__(self, path: str | Path = DEFAULT_DB_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.path), check_same_thread=False, timeout=30
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # -- 生命周期 ---------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _write(self):
        with self._lock, self._conn:
            yield self._conn

    # -- 写入 -------------------------------------------------------------
    def upsert_request(
        self, request_id: str, fields: Mapping[str, Any] | None = None
    ) -> None:
        """写入或更新一次请求；``None`` 不会覆盖已有非空值。"""

        updates = {k: v for k, v in (fields or {}).items() if k in REQUEST_FIELDS}
        for key in ("input_messages_json", "attributes_json"):
            value = updates.get(key)
            if value is not None and not isinstance(value, str):
                updates[key] = safe_json(value)
        now = time.time()
        with self._write() as conn:
            row = conn.execute(
                "SELECT * FROM requests WHERE id = ?", (request_id,)
            ).fetchone()
            values = dict(_DEFAULT_REQUEST)
            if row is not None:
                values.update(dict(row))
            for key, value in updates.items():
                if value is None and values.get(key) not in (None, ""):
                    continue
                if (
                    key == "status"
                    and values.get("status") in _TERMINAL_STATUSES
                    and value not in _TERMINAL_STATUSES
                ):
                    continue
                values[key] = value
            values["trace_id"] = values.get("trace_id") or ""
            values["created_at"] = (
                (row["created_at"] if row is not None else now) or now
            )
            values["updated_at"] = now
            conn.execute(
                """
                INSERT INTO requests (
                    id, trace_id, agent_call_id, player, conversation, provider,
                    model, status, started_at, ended_at, duration_ms,
                    input_tokens, output_tokens, error_code, error_message,
                    input_preview, output_text, input_messages_json,
                    system_prompt, tool_call_count, span_count, attributes_json,
                    created_at, updated_at, updated_seq
                ) VALUES (
                    :id, :trace_id, :agent_call_id, :player, :conversation,
                    :provider, :model, :status, :started_at, :ended_at,
                    :duration_ms, :input_tokens, :output_tokens, :error_code,
                    :error_message, :input_preview, :output_text,
                    :input_messages_json, :system_prompt, :tool_call_count,
                    :span_count, :attributes_json, :created_at, :updated_at,
                    COALESCE(:updated_seq, 0)
                )
                ON CONFLICT(id) DO UPDATE SET
                    trace_id=excluded.trace_id,
                    agent_call_id=excluded.agent_call_id,
                    player=excluded.player,
                    conversation=excluded.conversation,
                    provider=excluded.provider,
                    model=excluded.model,
                    status=excluded.status,
                    started_at=excluded.started_at,
                    ended_at=excluded.ended_at,
                    duration_ms=excluded.duration_ms,
                    input_tokens=excluded.input_tokens,
                    output_tokens=excluded.output_tokens,
                    error_code=excluded.error_code,
                    error_message=excluded.error_message,
                    input_preview=excluded.input_preview,
                    output_text=excluded.output_text,
                    input_messages_json=excluded.input_messages_json,
                    system_prompt=excluded.system_prompt,
                    tool_call_count=excluded.tool_call_count,
                    span_count=excluded.span_count,
                    attributes_json=excluded.attributes_json,
                    updated_at=excluded.updated_at,
                    updated_seq=COALESCE(excluded.updated_seq, requests.updated_seq)
                """,
                {"id": request_id, **values, "updated_seq": values.get("updated_seq")},
            )

    def upsert_span(self, span: Mapping[str, Any]) -> None:
        with self._write() as conn:
            conn.execute(
                """
                INSERT INTO spans (
                    trace_id, span_id, request_id, parent_id, name, kind,
                    scope, operation, status, start_ns, end_ns,
                    attributes_json, events_json
                ) VALUES (
                    :trace_id, :span_id, :request_id, :parent_id, :name, :kind,
                    :scope, :operation, :status, :start_ns, :end_ns,
                    :attributes_json, :events_json
                )
                ON CONFLICT(trace_id, span_id) DO UPDATE SET
                    request_id=excluded.request_id,
                    parent_id=excluded.parent_id,
                    name=excluded.name,
                    kind=excluded.kind,
                    scope=excluded.scope,
                    operation=excluded.operation,
                    status=excluded.status,
                    start_ns=excluded.start_ns,
                    end_ns=excluded.end_ns,
                    attributes_json=excluded.attributes_json,
                    events_json=excluded.events_json
                """,
                span,
            )

    def attach_spans(self, request_id: str, trace_id: str) -> None:
        """把同一 trace 中先到、尚未归属的 span 挂到请求上。"""

        with self._write() as conn:
            conn.execute(
                "UPDATE spans SET request_id=? WHERE trace_id=? AND "
                "(request_id IS NULL OR request_id='')",
                (request_id, trace_id),
            )

    def refresh_counts(self, request_id: str, trace_id: str) -> dict[str, int]:
        """按 trace 统计 span / 工具调用数，并写回 requests。"""

        with self._write() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS spans,
                       COALESCE(SUM(CASE WHEN operation = 'execute_tool' THEN 1 ELSE 0 END), 0)
                           AS tools
                FROM spans WHERE trace_id = ?
                """,
                (trace_id,),
            ).fetchone()
            payload = {"span_count": int(row["spans"]), "tool_call_count": int(row["tools"])}
            conn.execute(
                "UPDATE requests SET span_count=?, tool_call_count=?, updated_at=? WHERE id=?",
                (payload["span_count"], payload["tool_call_count"], time.time(), request_id),
            )
        return payload

    def record_event(
        self, request_id: str, event_type: str, payload: Mapping[str, Any] | None = None
    ) -> int:
        """追加变更事件并返回自增序号；SSE 用它做断线续传。"""

        now = time.time()
        body = truncate(safe_json(dict(payload or {})), MAX_EVENT_PAYLOAD_CHARS)
        with self._write() as conn:
            cursor = conn.execute(
                "INSERT INTO events (request_id, type, payload_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                (request_id, event_type, body, now),
            )
            seq = int(cursor.lastrowid or 0)
            conn.execute(
                "UPDATE requests SET updated_seq=?, updated_at=? WHERE id=?",
                (seq, now, request_id),
            )
        return seq

    # -- 读取 -------------------------------------------------------------
    def latest_seq(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
        return int(row[0])

    def events_after(self, seq: int, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, request_id, type, payload_json, created_at "
                "FROM events WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (int(seq), int(limit)),
            ).fetchall()
        return [
            {
                "seq": row["seq"],
                "request_id": row["request_id"],
                "type": row["type"],
                "payload": parse_json(row["payload_json"], {}) or {},
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM requests WHERE id = ?", (request_id,)
            ).fetchone()
        return _request_row(row) if row is not None else None

    def get_request_by_trace(self, trace_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM requests WHERE trace_id = ? ORDER BY created_at DESC LIMIT 1",
                (trace_id,),
            ).fetchone()
        return _request_row(row) if row is not None else None

    def get_spans(self, trace_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM spans WHERE trace_id = ? ORDER BY start_ns ASC",
                (trace_id,),
            ).fetchall()
        return [_span_row(row) for row in rows]

    def get_events(self, request_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, request_id, type, payload_json, created_at "
                "FROM events WHERE request_id = ? ORDER BY seq ASC",
                (request_id,),
            ).fetchall()
        return [
            {
                "seq": row["seq"],
                "type": row["type"],
                "payload": parse_json(row["payload_json"], {}) or {},
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def list_requests(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        player: str | None = None,
        status: str | None = None,
        provider: str | None = None,
        query: str | None = None,
        min_duration_ms: float | None = None,
        max_duration_ms: float | None = None,
        since: float | None = None,
        until: float | None = None,
    ) -> dict[str, Any]:
        where: list[str] = []
        params: list[Any] = []
        if player:
            where.append("player = ?")
            params.append(player)
        if status:
            where.append("status = ?")
            params.append(status)
        if provider:
            where.append("provider = ?")
            params.append(provider)
        if query:
            like = f"%{query}%"
            where.append(
                "(COALESCE(player,'') LIKE ? OR COALESCE(model,'') LIKE ? "
                "OR COALESCE(input_preview,'') LIKE ? OR COALESCE(output_text,'') LIKE ? "
                "OR COALESCE(conversation,'') LIKE ? OR id LIKE ?)"
            )
            params.extend([like] * 6)
        if min_duration_ms is not None:
            where.append("duration_ms >= ?")
            params.append(float(min_duration_ms))
        if max_duration_ms is not None:
            where.append("duration_ms <= ?")
            params.append(float(max_duration_ms))
        if since is not None:
            where.append("COALESCE(started_at, created_at) >= ?")
            params.append(float(since))
        if until is not None:
            where.append("COALESCE(started_at, created_at) <= ?")
            params.append(float(until))
        clause = f" WHERE {' AND '.join(where)}" if where else ""

        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        with self._lock:
            total_row = self._conn.execute(
                f"SELECT COUNT(*) FROM requests{clause}", params
            ).fetchone()
            rows = self._conn.execute(
                f"SELECT * FROM requests{clause} "
                "ORDER BY COALESCE(started_at, created_at) DESC, id DESC "
                "LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return {
            "items": [_request_row(row) for row in rows],
            "total": int(total_row[0]),
            "limit": limit,
            "offset": offset,
        }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS total,
                       COALESCE(SUM(status='ok'), 0) AS ok,
                       COALESCE(SUM(status='error'), 0) AS errors,
                       COALESCE(SUM(status='running'), 0) AS running,
                       COALESCE(SUM(status='incomplete'), 0) AS incomplete,
                       AVG(duration_ms) AS avg_duration,
                       MAX(COALESCE(started_at, created_at)) AS latest,
                       COALESCE(SUM(input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(output_tokens), 0) AS output_tokens
                FROM requests
                """
            ).fetchone()
            durations = [
                float(item[0])
                for item in self._conn.execute(
                    "SELECT duration_ms FROM requests WHERE duration_ms IS NOT NULL"
                ).fetchall()
            ]
        durations.sort()
        p95 = None
        if durations:
            index = min(len(durations) - 1, int(round(0.95 * (len(durations) - 1))))
            p95 = durations[index]
        return {
            "total": int(row["total"]),
            "ok": int(row["ok"]),
            "error": int(row["errors"]),
            "running": int(row["running"]),
            "incomplete": int(row["incomplete"]),
            "avg_duration_ms": row["avg_duration"],
            "p95_duration_ms": p95,
            "latest_started_at": row["latest"],
            "input_tokens": int(row["input_tokens"]),
            "output_tokens": int(row["output_tokens"]),
        }

    def facets(self) -> dict[str, Any]:
        with self._lock:
            players = [
                row[0]
                for row in self._conn.execute(
                    "SELECT DISTINCT player FROM requests "
                    "WHERE player IS NOT NULL AND player != '' ORDER BY player"
                )
            ]
            providers = [
                row[0]
                for row in self._conn.execute(
                    "SELECT DISTINCT provider FROM requests "
                    "WHERE provider IS NOT NULL AND provider != '' ORDER BY provider"
                )
            ]
            models = [
                row[0]
                for row in self._conn.execute(
                    "SELECT DISTINCT model FROM requests "
                    "WHERE model IS NOT NULL AND model != '' ORDER BY model"
                )
            ]
        return {"players": players, "providers": providers, "models": models}


def _request_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for key in ("input_messages_json", "attributes_json"):
        if key in item:
            item[key] = parse_json(item[key])
    return item


def _span_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["attributes"] = parse_json(item.pop("attributes_json", None), {}) or {}
    item["events"] = parse_json(item.pop("events_json", None), []) or []
    return item


def iter_request_items(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """测试辅助：把请求行转成可读 dict 列表。"""

    return [dict(item) for item in items]


__all__ = [
    "AuditStore",
    "DEFAULT_DB_PATH",
    "MAX_TEXT_CHARS",
    "REQUEST_FIELDS",
    "parse_json",
    "safe_json",
    "truncate",
]
