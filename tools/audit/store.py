"""审计数据的 SQLite 持久化。

设计要点：

- 单文件 SQLite（默认 ``data/audit.sqlite3``），WAL 模式，服务进程写、查看器进程读。
- requests / spans / events 保存脱敏记录，ledgers 保存已结束轮次的轨迹。
- 所有写入用一个进程内 ``RLock`` 串行化；连接 ``check_same_thread=False``，
  方便 Logfire 的批处理线程和测试线程共用。
- 超长文本按字符截断，避免单条消息把数据库撑爆。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tools.audit.redaction import scrub
from tools.audit.usage import CHAT_USAGE_INDEX, query_usage

DEFAULT_DB_PATH = Path("data/audit.sqlite3")

MAX_TEXT_CHARS = 200_000
MAX_ATTRIBUTES_CHARS = 400_000
MAX_EVENT_PAYLOAD_CHARS = 20_000
LEDGER_VERSION = 2  # 投影契约改变时，旧快照在下次读取时重算。

#: 会话聚合时空 / NULL conversation 的展示分组。
DEFAULT_CONVERSATION_KEY = "(default)"
DEFAULT_SESSION_LIMIT = 50
MAX_SESSION_LIMIT = 200
#: 轮次列表里的输出预览长度；完整正文仍可通过 ``/api/requests/{id}`` 读取。
SESSION_PREVIEW_CHARS = 500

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
CREATE TABLE IF NOT EXISTS ledgers (
    request_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT
);
CREATE TRIGGER IF NOT EXISTS ledger_request_insert AFTER INSERT ON requests BEGIN
    INSERT OR REPLACE INTO ledgers(request_id) VALUES (NEW.id);
END;
CREATE TRIGGER IF NOT EXISTS ledger_request_update AFTER UPDATE ON requests BEGIN
    UPDATE ledgers SET revision=revision+1, payload_json=NULL WHERE request_id=NEW.id;
END;
CREATE INDEX IF NOT EXISTS idx_events_request ON events(request_id);
CREATE INDEX IF NOT EXISTS idx_script_origin ON events(json_extract(payload_json, '$.origin_request_id'))
    WHERE type = 'step.script_feedback' AND json_valid(payload_json);
"""

# 会话视图只是在现有 ``requests`` 行上做查询层聚合，不新增表。
# ``base`` 统一规范化 conversation：空字符串 / NULL 落入 ``(default)`` 分组；
# ``previews`` 用窗口函数挑出该会话最早一条非空 ``input_preview`` 作为标题。
_SESSION_BASE_SQL = """
WITH base AS (
    SELECT
        r.id AS id,
        r.player AS player,
        COALESCE(NULLIF(r.conversation, ''), '(default)') AS conversation,
        COALESCE(r.started_at, r.created_at) AS activity_at,
        r.status AS status,
        r.input_tokens AS input_tokens,
        r.output_tokens AS output_tokens,
        r.input_preview AS input_preview
    FROM requests AS r
    WHERE r.player IS NOT NULL AND TRIM(r.player) != ''
),
aggregated AS (
    SELECT
        player,
        conversation,
        COUNT(*) AS turn_count,
        MIN(activity_at) AS first_activity_at,
        MAX(activity_at) AS last_activity_at,
        COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0) AS ok_count,
        COALESCE(SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END), 0) AS error_count,
        COALESCE(SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END), 0) AS running_count,
        COALESCE(SUM(input_tokens), 0) AS input_tokens,
        COALESCE(SUM(output_tokens), 0) AS output_tokens
    FROM base
    GROUP BY player, conversation
),
previews AS (
    SELECT
        player,
        conversation,
        input_preview,
        ROW_NUMBER() OVER (
            PARTITION BY player, conversation
            ORDER BY activity_at ASC, id ASC
        ) AS rn
    FROM base
    WHERE input_preview IS NOT NULL AND TRIM(input_preview) != ''
)
SELECT
    a.player AS player,
    a.conversation AS conversation,
    a.turn_count AS turn_count,
    a.first_activity_at AS first_activity_at,
    a.last_activity_at AS last_activity_at,
    a.ok_count AS ok_count,
    a.error_count AS error_count,
    a.running_count AS running_count,
    a.input_tokens AS input_tokens,
    a.output_tokens AS output_tokens,
    p.input_preview AS title_preview
FROM aggregated AS a
LEFT JOIN previews AS p
    ON p.player = a.player
   AND p.conversation = a.conversation
   AND p.rn = 1
"""

_SESSION_ORDER_SQL = """
ORDER BY a.last_activity_at DESC, a.player ASC, a.conversation ASC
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
    if len(text) > limit:
        return json.dumps({"__truncated__": True, "size": len(text)})
    return text


def parse_json(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _upgrade_audit_db(conn: sqlite3.Connection) -> None:
    """旧库只在首次打开时清理一次。清理和版本号在同一事务提交。"""
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
            return
        for table, fields in (
            ("requests", REQUEST_FIELDS),
            ("spans", (
                "name", "kind", "scope", "operation", "status", "attributes_json", "events_json",
            )),
            ("events", ("payload_json",)),
        ):
            rows = conn.execute(f"SELECT rowid, {', '.join(fields)} FROM {table} ORDER BY rowid")
            for row in rows:
                cleaned = [scrub(value) for value in row[1:]]
                if tuple(cleaned) != row[1:]:
                    assignments = ", ".join(f"{key}=?" for key in fields)
                    conn.execute(f"UPDATE {table} SET {assignments} WHERE rowid=?", [*cleaned, row[0]])
        conn.execute("INSERT OR IGNORE INTO ledgers(request_id) SELECT id FROM requests")
        conn.execute("PRAGMA user_version=1")


class AuditStore:
    """线程安全、进程间共享的审计存储。"""

    def __init__(self, path: str | Path = DEFAULT_DB_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.path), check_same_thread=False, timeout=120
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA + CHAT_USAGE_INDEX)
            _upgrade_audit_db(self._conn)
            self._conn.execute("PRAGMA busy_timeout=5000")

    # -- 生命周期 ---------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._conn:
            yield self._conn

    # -- 写入 -------------------------------------------------------------
    def upsert_request(
        self, request_id: str, fields: Mapping[str, Any] | None = None
    ) -> None:
        """写入或更新一次请求；``None`` 不会覆盖已有非空值。"""

        updates = {k: scrub(v) for k, v in (fields or {}).items() if k in REQUEST_FIELDS}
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
            # 判定只看**已落库**的那一行，不能看循环里逐步更新的 values：同一次
            # upsert 先写 status=error 再写 error_code / error_message 时，后者会被
            # 自己刚写的终态挡掉。
            existing_terminal_error = (
                row is not None
                and row["status"] in _TERMINAL_STATUSES
                and bool(row["error_code"])
            )
            for key, value in updates.items():
                # Host 在受理时记录的玩家原文优先，根 span 末尾可能是补充、重试或脚本诊断。
                if key == "input_preview" and values.get(key) and "input_messages_json" in updates:
                    continue
                if value is None and values.get(key) not in (None, ""):
                    continue
                if (
                    key == "status"
                    and values.get("status") in _TERMINAL_STATUSES
                    and value not in _TERMINAL_STATUSES
                ):
                    continue
                # 宿主在 ``_run`` 里同步写了脱敏后的语义错误码（CANCELLED /
                # TIMEOUT / USAGE_LIMIT / LLM_ERROR），根 span 要等
                # BatchSpanProcessor（~250ms）才导出，带的是 OTel 异常类名与原始消息。
                # 终态行上的 error_code / error_message 不允许被 span 覆盖，否则
                # 「玩家主动停止」会被改写成 ``asyncio.exceptions.CancelledError``，
                # 原始异常消息也会绕过 sanitize_error 落库。
                # 模型成功后，宿主提交草稿仍可能失败。晚到的根 span 只能补充观测数据。
                if existing_terminal_error and key in ("status", "error_code", "error_message"):
                    continue
                if existing_terminal_error and updates.get("status") == "ok" and key in (
                    "output_text", "ended_at", "duration_ms",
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
        clean = scrub(dict(span))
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
                clean,
            )
            self._invalidate_trace(conn, clean["trace_id"])

    @staticmethod
    def _invalidate_trace(conn: sqlite3.Connection, trace_id: str) -> None:
        conn.execute(
            "UPDATE ledgers SET revision=revision+1, payload_json=NULL "
            "WHERE request_id IN (SELECT id FROM requests WHERE trace_id=?)", (trace_id,),
        )

    def attach_spans(self, request_id: str, trace_id: str) -> None:
        """把同一 trace 中先到、尚未归属的 span 挂到请求上。"""

        with self._write() as conn:
            cursor = conn.execute(
                "UPDATE spans SET request_id=? WHERE trace_id=? AND "
                "(request_id IS NULL OR request_id='')",
                (request_id, trace_id),
            )
            if cursor.rowcount:
                self._invalidate_trace(conn, trace_id)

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
        body = safe_json(scrub(dict(payload or {})), limit=MAX_EVENT_PAYLOAD_CHARS)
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
            if event_type == "step.script_feedback" and payload:
                origin = payload.get("origin_request_id")
                if isinstance(origin, str):
                    conn.execute(
                        "UPDATE ledgers SET revision=revision+1, payload_json=NULL WHERE request_id=?",
                        (origin,),
                    )
        return seq

    def get_ledger(self, request_id: str) -> tuple[int | None, dict[str, Any] | None]:
        """运行中的请求不保存快照。版本号用于防止旧结果覆盖迟到的事件。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT revision, payload_json FROM ledgers JOIN requests ON id=request_id "
                "WHERE request_id=? AND status!='running'", (request_id,),
            ).fetchone()
        if row is None:
            return None, None
        payload = json.loads(row[1]) if row[1] else None
        if payload and payload.pop("ledger_version", None) != LEDGER_VERSION:
            payload = None
        return row[0], payload

    def save_ledger(self, request_id: str, revision: int, payload: dict[str, Any]) -> None:
        body = json.dumps({**payload, "ledger_version": LEDGER_VERSION},
                          ensure_ascii=False, separators=(",", ":"))
        with self._write() as conn:
            conn.execute(
                "UPDATE ledgers SET payload_json=? WHERE request_id=? AND revision=?",
                (body, request_id, revision),
            )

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

    def get_request(self, request_id: str, *, ledger: bool = False) -> dict[str, Any] | None:
        columns = (
            "id, trace_id, status, started_at, ended_at, error_code, error_message, "
            "input_preview, output_text, input_messages_json" if ledger else "*"
        )
        with self._lock:
            row = self._conn.execute(
                f"SELECT {columns} FROM requests WHERE id = ?", (request_id,)
            ).fetchone()
        return _request_row(row) if row is not None else None

    def get_request_by_trace(self, trace_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM requests WHERE trace_id = ? ORDER BY created_at DESC LIMIT 1",
                (trace_id,),
            ).fetchone()
        return _request_row(row) if row is not None else None

    def get_spans(self, trace_id: str, *, ledger: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM spans WHERE trace_id = ? ORDER BY start_ns ASC",
                (trace_id,),
            ).fetchall()
        return [_span_row(row, ledger=ledger) for row in rows]

    def get_span(self, trace_id: str, span_id: str) -> dict[str, Any] | None:
        """单条 span；SSE 回放旧事件（payload 里没有完整增量）时补齐用。"""

        if not trace_id or not span_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM spans WHERE trace_id = ? AND span_id = ?",
                (trace_id, span_id),
            ).fetchone()
        return _span_row(row) if row is not None else None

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

    def trajectory_events(self, request_id: str) -> list[dict[str, Any]]:
        """原请求可查同一发布者在后续请求中的提醒状态，不复制消费请求的正文。"""

        events = self.get_events(request_id)
        if not any(event["type"] == "script.runtime_error" for event in events):
            return events
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT e.seq, e.created_at, e.request_id,
                       json_extract(e.payload_json, '$.feedback_id') AS feedback_id,
                       json_extract(e.payload_json, '$.status') AS status
                FROM events AS e JOIN requests AS consumer ON consumer.id = e.request_id
                JOIN requests AS origin ON origin.id = ? AND origin.player = consumer.player
                WHERE e.type = 'step.script_feedback' AND json_valid(e.payload_json)
                  AND json_extract(e.payload_json, '$.origin_request_id') = origin.id
                  AND e.request_id != origin.id AND origin.player != ''
                ORDER BY e.seq
                """,
                (request_id,),
            ).fetchall()
        for row in rows:
            events.append({
                "type": "step.script_feedback", "seq": row["seq"], "created_at": row["created_at"],
                "request_id": row["request_id"],
                "payload": {"origin_request_id": request_id, "feedback_id": row["feedback_id"],
                            "status": row["status"]},
            })
        return events

    def list_requests(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        player: str | None = None,
        conversation: str | None = None,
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
        if conversation:
            # 与会话聚合一致：空 / NULL / 字面量 ``(default)`` 归入同一个默认分组。
            if normalize_conversation(conversation) == DEFAULT_CONVERSATION_KEY:
                where.append(
                    "(conversation IS NULL OR conversation = '' "
                    "OR conversation = ?)"
                )
                params.append(DEFAULT_CONVERSATION_KEY)
            else:
                where.append("conversation = ?")
                params.append(conversation)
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

    # -- 会话聚合 ---------------------------------------------------------
    def list_sessions(
        self,
        *,
        limit: int = DEFAULT_SESSION_LIMIT,
        offset: int = 0,
        player: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        """按 ``(player, conversation)`` 聚合请求，返回会话列表。

        - 归并依据现有 ``requests`` 行，不新增表或迁移。
        - 同一会话的多轮仍各自是独立请求/trace；这里只提供会话级汇总。
        - 空 / NULL conversation 统一归入 ``(default)`` 分组。
        - ``query`` 匹配 player / conversation / 标题，以及该会话**任意一轮**的
          ``input_preview`` / ``output_text``；聚合数字不受搜索影响。
        """

        limit, offset = _sanitize_paging(limit, offset)
        player = player.strip() if isinstance(player, str) and player.strip() else None
        query = query.strip() if isinstance(query, str) and query.strip() else None

        where, params = _session_where(player, query)
        rows_sql = (
            _SESSION_BASE_SQL
            + where
            + _SESSION_ORDER_SQL
            + " LIMIT ? OFFSET ?"
        )
        # total 与列表共用同一套过滤，避免「搜到 3 条但 total 是 50」。
        total_sql = f"SELECT COUNT(*) FROM ({_SESSION_BASE_SQL}{where})"
        with self._lock:
            total_row = self._conn.execute(total_sql, params).fetchone()
            rows = self._conn.execute(
                rows_sql, [*params, limit, offset]
            ).fetchall()
        return {
            "items": [_session_row(row) for row in rows],
            "total": int(total_row[0]) if total_row is not None else 0,
            "limit": limit,
            "offset": offset,
        }

    def get_session(
        self, player: str, conversation: str | None
    ) -> dict[str, Any] | None:
        """返回单个会话的汇总；没有匹配请求时返回 ``None``。"""

        normalized = normalize_conversation(conversation)
        if not player:
            return None
        sql = (
            _SESSION_BASE_SQL
            + " WHERE a.player = ? AND a.conversation = ? LIMIT 1"
        )
        with self._lock:
            row = self._conn.execute(sql, (player, normalized)).fetchone()
        return _session_row(row) if row is not None else None

    def get_session_turns(
        self, player: str, conversation: str | None
    ) -> list[dict[str, Any]]:
        """返回会话的轮次摘要，按开始时间升序（同一会话内一轮一个 request）。"""

        normalized = normalize_conversation(conversation)
        if normalized == DEFAULT_CONVERSATION_KEY:
            condition = (
                "(conversation IS NULL OR conversation = '' "
                "OR conversation = '(default)')"
            )
        else:
            condition = "conversation = ?"
        params: list[Any] = [player] if normalized == DEFAULT_CONVERSATION_KEY else [
            player,
            normalized,
        ]
        sql = (
            "SELECT id, player, conversation, status, started_at, ended_at, "
            "duration_ms, input_tokens, output_tokens, error_code, "
            "error_message, input_preview, output_text, trace_id, created_at "
            "FROM requests "
            f"WHERE player = ? AND {condition} "
            "ORDER BY COALESCE(started_at, created_at) ASC, id ASC"
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_turn_row(row) for row in rows]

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

    def usage(
        self,
        *,
        start: float | None = None,
        end: float | None = None,
        bucket: str = "day",
        offset_minutes: int = 0,
        player: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """全库用量和筛选选项；跨进程写入不能让趋势与排名来自不同时刻。"""

        if bucket not in ("hour", "day"):
            raise ValueError("bucket must be hour or day")
        if not -14 * 60 <= offset_minutes <= 14 * 60:
            raise ValueError("invalid offset_minutes")
        if start is not None and end is not None and start >= end:
            raise ValueError("start must be before end")
        with self._lock, self._conn:
            self._conn.execute("BEGIN")
            result = query_usage(
                self._conn,
                start=start,
                end=end,
                bucket=bucket,
                offset_minutes=offset_minutes,
                player=player,
                model=model,
                default_conversation=DEFAULT_CONVERSATION_KEY,
            )
            facets = self.facets()
            result["filters"] = {"players": facets["players"], "models": facets["models"]}
            return result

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


def _sanitize_paging(limit: Any, offset: Any) -> tuple[int, int]:
    """把外部传入的分页参数收拢到安全范围。"""

    try:
        limit_value = int(limit)
    except (TypeError, ValueError):
        limit_value = DEFAULT_SESSION_LIMIT
    try:
        offset_value = int(offset)
    except (TypeError, ValueError):
        offset_value = 0
    return max(1, min(limit_value, MAX_SESSION_LIMIT)), max(0, offset_value)


def normalize_conversation(value: str | None) -> str:
    """空 / NULL conversation 统一映射到 ``(default)`` 分组。"""

    if value is None:
        return DEFAULT_CONVERSATION_KEY
    text = str(value)
    return text if text else DEFAULT_CONVERSATION_KEY


def _session_where(
    player: str | None, query: str | None = None
) -> tuple[str, list[Any]]:
    """会话列表的 WHERE 子句：玩家精确过滤 + 全文搜索。

    搜索命中「会话里任意一轮」的内容，因此用 EXISTS 子查询而不是过滤 ``base``，
    否则命中会话的 ``turn_count`` / token 汇总会变成被搜到的那一轮。
    """

    clauses: list[str] = []
    params: list[Any] = []
    if player is not None:
        clauses.append("a.player = ?")
        params.append(player)
    if query is not None:
        like = f"%{query}%"
        clauses.append(
            "(a.player LIKE ? OR a.conversation LIKE ? "
            "OR COALESCE(p.input_preview, '') LIKE ? "
            "OR EXISTS ("
            "SELECT 1 FROM requests AS r2 "
            "WHERE r2.player = a.player "
            "AND COALESCE(NULLIF(r2.conversation, ''), '(default)') = a.conversation "
            "AND (COALESCE(r2.input_preview, '') LIKE ? "
            "OR COALESCE(r2.output_text, '') LIKE ?)))"
        )
        params.extend([like] * 5)
    if not clauses:
        return "", []
    return f" WHERE {' AND '.join(clauses)}", params


def _compact_preview(
    value: str | None, limit: int = SESSION_PREVIEW_CHARS
) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _session_row(row: sqlite3.Row) -> dict[str, Any]:
    conversation = normalize_conversation(row["conversation"])
    raw_title = row["title_preview"]
    title = (
        raw_title.strip()
        if isinstance(raw_title, str) and raw_title.strip()
        else conversation
    )
    return {
        "player": row["player"],
        "conversation": conversation,
        "title": title,
        "turn_count": int(row["turn_count"] or 0),
        "first_activity_at": row["first_activity_at"],
        "last_activity_at": row["last_activity_at"],
        "ok_count": int(row["ok_count"] or 0),
        "error_count": int(row["error_count"] or 0),
        "running_count": int(row["running_count"] or 0),
        "input_tokens": int(row["input_tokens"] or 0),
        "output_tokens": int(row["output_tokens"] or 0),
    }


def _turn_row(row: sqlite3.Row) -> dict[str, Any]:
    input_tokens = int(row["input_tokens"] or 0)
    output_tokens = int(row["output_tokens"] or 0)
    return {
        "id": row["id"],
        "run_id": row["id"],
        "player": row["player"],
        "conversation": normalize_conversation(row["conversation"]),
        "status": row["status"] or "unknown",
        "input_preview": row["input_preview"],
        "output_preview": _compact_preview(row["output_text"]),
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "duration_ms": row["duration_ms"],
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "error_code": row["error_code"],
        "error_message": row["error_message"],
        "trace_id": row["trace_id"] or "",
        "created_at": row["created_at"],
    }


def _request_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for key in ("input_messages_json", "attributes_json"):
        if key in item:
            item[key] = parse_json(item[key])
    return item


def _span_row(
    row: sqlite3.Row, *, ledger: bool = False,
) -> dict[str, Any]:
    item = dict(row)
    raw = item.pop("attributes_json", None)
    item["attributes"] = parse_json(raw, {}) or {}
    if isinstance(raw, str) and raw.endswith("…[truncated]"):
        item["attributes"] = {"__truncated__": True}
    if ledger and isinstance(item["attributes"], dict):
        attrs = item["attributes"]
        for field in (
            "pydantic_ai.all_messages", "model_request_parameters", "gen_ai.tool.definitions",
        ):
            attrs.pop(field, None)
        # 注入归属、工具回执和中断标记共用解析后的输入，不重复解析整段历史。
        for field in ("gen_ai.input.messages", "gen_ai.system_instructions", "pydantic_ai.instructions"):
            rows = parse_json(attrs.get(field))
            if isinstance(rows, list):
                attrs[field] = rows
    item["events"] = parse_json(item.pop("events_json", None), []) or []
    return item


def iter_request_items(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """测试辅助：把请求行转成可读 dict 列表。"""

    return [dict(item) for item in items]


__all__ = [
    "AuditStore",
    "DEFAULT_CONVERSATION_KEY",
    "DEFAULT_DB_PATH",
    "DEFAULT_SESSION_LIMIT",
    "MAX_SESSION_LIMIT",
    "MAX_TEXT_CHARS",
    "REQUEST_FIELDS",
    "SESSION_PREVIEW_CHARS",
    "normalize_conversation",
    "parse_json",
    "safe_json",
    "truncate",
]
