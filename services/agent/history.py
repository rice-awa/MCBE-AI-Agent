"""JSONL conversation storage.

磁盘布局::

    <root>/<safe_player>/<safe_conversation_id>.jsonl

第一行是会话头::

    {"kind":"meta","version":1,"player_name":...,"conversation_id":...,
     "numeric_id":1,"title":"","created_at":...,"updated_at":...}

之后每个已运行的聊天轮次追加一行::

    {"kind":"turn","version":1,"run_id":...,"timestamp":...,"status":"ok","code":null,
     "user":"...","assistant":"...","usage":{"i":0,"o":0},
     "messages":[<ModelMessagesTypeAdapter JSON>]}

旧 ``.json`` 文件不读取、不迁移。损坏/半截行在加载时跳过，不会让整个会话
不可读。数字 ID 按玩家独立分配、只增不复用；分配过程在进程内串行化。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ToolReturnPart,
    UserPromptPart,
)

from config.logging import get_logger
from services.agent.reminders import Reminder

logger = get_logger(__name__)

_FORMAT_VERSION = 1
_TITLE_LIMIT = 30
_MAX_SEGMENT_LENGTH = 120
_MAX_RECENT_TURNS = 200

_MessageList = list[ModelMessage]
_TurnList = list[dict[str, object]]


def _strip_legacy_abort(messages: list[ModelMessage | None], row: dict[str, Any]) -> None:
    """旧宿主在真实输入之后追加固定标记，可能与回执合并为同一条请求。"""
    if not messages or row.get("status") not in ("failed", "timeout", "cancelled"):
        return
    last = messages[-1]
    if not isinstance(last, ModelRequest) or not last.parts:
        return
    if (last.metadata or {}).get("player_prompt_tail"):
        return
    part = last.parts[-1]
    marker = (
        f"<turn_aborted>本轮中断（{row.get('code') or 'LLM_ERROR'}）。未收到回执的操作结果未知，可能已部分生效。"
        "以新消息为准，新问题不要续做旧任务；续做前先核对现场，不要盲目重放。</turn_aborted>"
    )
    if not isinstance(part, UserPromptPart) or part.content != marker:
        return
    # 玩家自己发送完整标记时，不能把唯一的玩家输入当成宿主追加的内容。
    if not any(
        isinstance(p, UserPromptPart) and p is not part
        for message in messages if message is not None
        for p in message.parts
    ):
        return
    # 独立标记占用原始索引，等应用 summary 的绝对边界后再跳过空位。
    messages[-1] = replace(last, parts=last.parts[:-1]) if len(last.parts) > 1 else None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _safe_segment(value: str) -> str:
    """把任意标识编码成单层安全文件名，杜绝路径穿越。"""

    encoded = quote(value, safe="")
    if not encoded:
        return "%00"
    if encoded in {".", ".."}:
        return encoded.replace(".", "%2E")
    if len(encoded) > _MAX_SEGMENT_LENGTH:
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
        encoded = f"{encoded[:_MAX_SEGMENT_LENGTH - 17]}-{digest}"
    return encoded


def _truncate_title(text: str) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= _TITLE_LIMIT:
        return normalized
    return normalized[:_TITLE_LIMIT] + "…"


def _parse_line(line: str) -> dict[str, Any] | None:
    try:
        raw = json.loads(line)
    except ValueError:
        return None
    return raw if isinstance(raw, dict) else None


class ConversationStore:
    """Versioned JSONL conversation store; all methods are synchronous file IO."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self._lock_guard = threading.Lock()
        self._player_locks: dict[str, threading.Lock] = {}

    # -- paths ------------------------------------------------------------
    @property
    def root(self) -> Path:
        return self._root

    def ensure_root(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)

    def _player_dir(self, player_name: str) -> Path:
        return self._root / _safe_segment(player_name)

    def _conversation_path(self, player_name: str, conversation_id: str) -> Path:
        return self._player_dir(player_name) / f"{_safe_segment(conversation_id)}.jsonl"

    def _player_lock(self, player_name: str) -> threading.Lock:
        key = _safe_segment(player_name)
        with self._lock_guard:
            lock = self._player_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._player_locks[key] = lock
            return lock

    # -- raw line helpers -------------------------------------------------
    @staticmethod
    def _read_lines(path: Path) -> list[str]:
        try:
            with path.open("r", encoding="utf-8") as handle:
                return handle.readlines()
        except OSError:
            return []

    @classmethod
    def _read_meta(cls, path: Path, lines: Sequence[str] | None = None) -> dict[str, Any] | None:
        source = list(lines) if lines is not None else cls._read_lines(path)
        if not source:
            return None
        raw = _parse_line(source[0])
        if raw is None or raw.get("kind") != "meta" or raw.get("version") != _FORMAT_VERSION:
            return None
        return raw

    def _write_lines(self, path: Path, lines: Sequence[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text("".join(lines), encoding="utf-8")
        os.replace(temporary, path)

    def _conversation_ids(self, player_name: str) -> list[Path]:
        try:
            return sorted(self._player_dir(player_name).glob("*.jsonl"))
        except OSError:
            return []

    def _next_numeric(self, player_name: str) -> int:
        highest = 0
        for path in self._conversation_ids(player_name):
            meta = self._read_meta(path)
            if meta is None:
                continue
            numeric = meta.get("numeric_id")
            if isinstance(numeric, int) and numeric > highest:
                highest = numeric
        return highest + 1

    def _new_meta(
        self, player_name: str, conversation_id: str, numeric_id: int
    ) -> dict[str, Any]:
        now = _now_iso()
        return {
            "kind": "meta",
            "version": _FORMAT_VERSION,
            "player_name": player_name,
            "conversation_id": conversation_id,
            "numeric_id": numeric_id,
            "title": "",
            "created_at": now,
            "updated_at": now,
        }

    # -- conversations ----------------------------------------------------
    def create_conversation(
        self, player_name: str, conversation_id: str | None = None
    ) -> dict[str, object]:
        """Allocate a numeric id and write the meta header for a new conversation."""

        with self._player_lock(player_name):
            if conversation_id:
                path = self._conversation_path(player_name, conversation_id)
                meta = self._read_meta(path)
                if meta is not None:
                    return {
                        "conversation_id": str(meta.get("conversation_id") or conversation_id),
                        "numeric_id": meta.get("numeric_id"),
                        "title": str(meta.get("title") or ""),
                    }
                resolved_id = conversation_id
            else:
                resolved_id = self._unique_conversation_id(player_name)

            meta = self._new_meta(
                player_name, resolved_id, self._next_numeric(player_name)
            )
            path = self._conversation_path(player_name, resolved_id)
            self._write_lines(path, [json.dumps(meta, ensure_ascii=False) + "\n"])
            return {
                "conversation_id": resolved_id,
                "numeric_id": meta["numeric_id"],
                "title": "",
            }

    def _unique_conversation_id(self, player_name: str) -> str:
        for _ in range(100):
            candidate = f"c-{uuid4().hex[:8]}"
            if not self._conversation_path(player_name, candidate).is_file():
                return candidate
        return f"c-{uuid4().hex}"

    def append_turn(
        self,
        player_name: str,
        conversation_id: str,
        *,
        run_id: str,
        user: str,
        assistant: str,
        usage: dict[str, int] | None,
        messages: Sequence[ModelMessage],
        reminders: Sequence[Reminder] | None = None,
        status: str = "ok",
        code: str | None = None,
    ) -> None:
        """在同一行原子保存轨迹与独立终态。

        ``reminders`` 只写入结构化 durable 条目（``key`` / ``text`` / ``priority``）；
        volatile 条目被忽略。不写渲染后的 ``<system-reminder>`` 文本，也不混进
        ``messages``。没有 durable 条目不写该字段，保持旧行的形状。
        """

        with self._player_lock(player_name):
            path = self._conversation_path(player_name, conversation_id)
            lines = self._read_lines(path)
            meta = self._read_meta(path, lines)
            body = lines[1:] if lines else []
            if meta is None:
                meta = self._new_meta(
                    player_name,
                    conversation_id,
                    self._next_numeric(player_name),
                )

            now = _now_iso()
            if not meta.get("title") and user.strip():
                meta["title"] = _truncate_title(user)
            meta["updated_at"] = now

            turn = {
                "kind": "turn",
                "version": _FORMAT_VERSION,
                "run_id": run_id,
                "timestamp": now,
                "status": status,
                "code": code,
                "user": user,
                "assistant": assistant,
                "usage": {
                    "i": int((usage or {}).get("i", 0)),
                    "o": int((usage or {}).get("o", 0)),
                },
                "messages": ModelMessagesTypeAdapter.dump_python(
                    list(messages), mode="json"
                ),
            }
            durable = [
                item for item in (reminders or ()) if item.durability == "durable"
            ]
            if durable:
                turn["reminders"] = [
                    {
                        "key": item.key,
                        "text": item.text,
                        "priority": item.priority,
                    }
                    for item in durable
                ]
            new_lines = [json.dumps(meta, ensure_ascii=False) + "\n", *body]
            new_lines.append(json.dumps(turn, ensure_ascii=False) + "\n")
            self._write_lines(path, new_lines)

    def latest_durable_reminders(
        self, player_name: str, conversation_id: str
    ) -> list[Reminder]:
        """最后一条 ``turn`` 行携带的 durable 提醒；没有时返回空列表。

        ``summary`` 行不携带提醒；损坏条目被跳过，不影响会话读取。
        """

        path = self._conversation_path(player_name, conversation_id)
        for line in reversed(self._read_lines(path)[1:]):
            raw = _parse_line(line)
            if raw is None or raw.get("kind") != "turn":
                continue
            entries = raw.get("reminders")
            if not isinstance(entries, list):
                return []
            reminders: list[Reminder] = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                key = entry.get("key")
                text = entry.get("text")
                priority = entry.get("priority", 0)
                if not isinstance(key, str) or not isinstance(text, str):
                    continue
                if not isinstance(priority, int) or isinstance(priority, bool):
                    priority = 0
                reminders.append(
                    Reminder(
                        key=key,
                        text=text,
                        priority=priority,
                        durability="durable",
                    )
                )
            return reminders
        return []

    def append_summary(
        self,
        player_name: str,
        conversation_id: str,
        *,
        run_id: str,
        messages: Sequence[ModelMessage],
        kept_messages: int,
        covered_turns: int,
        provider: str | None,
        model: str | None,
        usage: dict[str, int] | None,
        expected_history: list[ModelMessage] | None = None,
    ) -> list[ModelMessage] | None:
        """Append a summary, or return fresh history if the input changed.

        Compare the effective history before request-specific redaction while
        holding the same player lock as the write. A stale summary is discarded.

        ``messages`` is the compacted summary prefix; ``kept_messages`` is the
        verbatim tail length kept after it. The absolute boundary
        ``covered_messages`` is derived here from the on-disk ``turn`` stream
        by counting visible messages backwards from the end:
        the caller only ever sees the *effective* history (summary prefix + tail),
        so ``len(input) - kept_messages`` would undercount by the previous summary
        prefix on every compaction after the first. Deriving it from the turn rows
        keeps ``load()``'s ``prefix + turn_messages[covered:]`` contract exact for
        repeated compactions. ``turn`` rows are never rewritten.
        """

        with self._player_lock(player_name):
            path = self._conversation_path(player_name, conversation_id)
            lines = self._read_lines(path)
            meta = self._read_meta(path, lines)
            body = lines[1:] if lines else []
            if meta is None:
                meta = self._new_meta(
                    player_name, conversation_id, self._next_numeric(player_name)
                )
            meta["updated_at"] = _now_iso()

            turn_messages = self._collect_turn_messages(
                lines, player_name=player_name, conversation_id=conversation_id
            )
            if expected_history is not None:
                current = self._effective_history(lines, turn_messages, player_name, conversation_id)
                if current != expected_history:
                    return current
            covered_messages = len(turn_messages)
            remaining = kept_messages
            while remaining > 0 and covered_messages:
                covered_messages -= 1
                if turn_messages[covered_messages] is not None:
                    remaining -= 1

            summary = {
                "kind": "summary",
                "version": _FORMAT_VERSION,
                "run_id": run_id,
                "timestamp": _now_iso(),
                "messages": ModelMessagesTypeAdapter.dump_python(
                    list(messages), mode="json"
                ),
                "covered_messages": int(covered_messages),
                "kept_messages": int(kept_messages),
                "covered_turns": int(covered_turns),
                "provider": provider,
                "model": model,
                "usage": {
                    "i": int((usage or {}).get("i", 0)),
                    "o": int((usage or {}).get("o", 0)),
                },
            }
            new_lines = [json.dumps(meta, ensure_ascii=False) + "\n", *body]
            new_lines.append(json.dumps(summary, ensure_ascii=False) + "\n")
            self._write_lines(path, new_lines)
            return None

    @staticmethod
    def _latest_summary(lines: Sequence[str]) -> dict[str, Any] | None:
        """Return the last valid ``summary`` row, or ``None``.

        Validity: ``messages`` is a list and either ``covered_messages`` (absolute
        prefix boundary) or ``kept_messages`` (legacy tail count) is a non-negative
        int. Corrupt summary rows are ignored so a damaged line cannot break loading.
        """

        latest: dict[str, Any] | None = None
        for line in lines:
            raw = _parse_line(line)
            if raw is None or raw.get("kind") != "summary":
                continue
            raw_messages = raw.get("messages")
            if not isinstance(raw_messages, list):
                continue
            covered = raw.get("covered_messages")
            kept = raw.get("kept_messages")
            has_covered = isinstance(covered, int) and not isinstance(covered, bool) and covered >= 0
            has_kept = isinstance(kept, int) and not isinstance(kept, bool) and kept >= 0
            if not has_covered and not has_kept:
                continue
            latest = raw
        return latest

    def latest_summary_covered_turns(
        self, player_name: str, conversation_id: str
    ) -> int:
        """上一次压缩累计覆盖的轮次数（无摘要行时为 0），供增量摘要累计。"""

        path = self._conversation_path(player_name, conversation_id)
        lines = self._read_lines(path)
        if not lines:
            return 0
        summary = self._latest_summary(lines[1:])
        if summary is None:
            return 0
        covered = summary.get("covered_turns")
        if isinstance(covered, int) and not isinstance(covered, bool) and covered >= 0:
            return covered
        return 0

    def remove_turn(
        self, player_name: str, conversation_id: str, run_id: str
    ) -> bool:
        """Remove the last turn with ``run_id``; return whether one was removed.

        Used to roll back a turn whose run was cancelled or discarded after the
        write started.  Missing files, corrupt lines and absent ``run_id`` are
        all tolerated.  The meta title is recomputed from the first remaining
        user turn and ``updated_at`` is refreshed.
        """

        with self._player_lock(player_name):
            path = self._conversation_path(player_name, conversation_id)
            lines = self._read_lines(path)
            meta = self._read_meta(path, lines)
            if meta is None:
                return False

            body = lines[1:]
            removed = False
            for index in range(len(body) - 1, -1, -1):
                raw = _parse_line(body[index])
                if (
                    raw is not None
                    and raw.get("kind") == "turn"
                    and raw.get("run_id") == run_id
                ):
                    del body[index]
                    removed = True
                    break
            if not removed:
                return False

            title = ""
            for line in body:
                raw = _parse_line(line)
                if raw is None or raw.get("kind") != "turn":
                    continue
                user = str(raw.get("user") or "")
                if user.strip():
                    title = _truncate_title(user)
                    break

            meta["title"] = title
            meta["updated_at"] = _now_iso()
            new_lines = [json.dumps(meta, ensure_ascii=False) + "\n", *body]
            self._write_lines(path, new_lines)
            return True

    @staticmethod
    def _collect_turn_messages(
        lines: Sequence[str], *, player_name: str, conversation_id: str
    ) -> list[ModelMessage | None]:
        """Parse every valid ``turn`` row into one concatenated message stream.

        This is the frame ``covered_messages`` indexes into, so both ``load()`` and
        ``append_summary()`` must use this exact parsing/skip behaviour.
        """

        turn_messages: list[ModelMessage | None] = []
        for line in lines[1:]:
            raw = _parse_line(line)
            if raw is None or raw.get("kind") != "turn":
                if line.strip() and not (raw and raw.get("kind") == "summary"):
                    logger.debug(
                        "conversation_turn_skipped",
                        player_name=player_name,
                        conversation_id=conversation_id,
                    )
                continue
            raw_messages = raw.get("messages")
            if not isinstance(raw_messages, list):
                continue
            try:
                messages: list[ModelMessage | None] = list(
                    ModelMessagesTypeAdapter.validate_python(raw_messages)
                )
            except Exception:  # noqa: BLE001 - 损坏轮次跳过，不拖垮整个会话
                logger.debug(
                    "conversation_turn_invalid",
                    player_name=player_name,
                    conversation_id=conversation_id,
                )
                continue
            _strip_legacy_abort(messages, raw)
            turn_messages.extend(messages)
        return turn_messages

    def load(self, player_name: str, conversation_id: str) -> _MessageList:
        """Return the effective history: latest summary prefix + trailing turns.

        ``turn`` rows are always the full record; when a ``summary`` row is present
        the compacted prefix it carries replaces the first ``covered_messages``
        messages of the accumulated ``turn`` stream, and the rest is appended
        verbatim.  Rows without ``covered_messages`` (legacy) fall back to the last
        ``kept_messages`` messages.  Nothing after the boundary is ever dropped.
        """

        path = self._conversation_path(player_name, conversation_id)
        lines = self._read_lines(path)
        if not lines:
            return []

        turn_messages = self._collect_turn_messages(
            lines, player_name=player_name, conversation_id=conversation_id
        )
        return self._effective_history(lines, turn_messages, player_name, conversation_id)

    def _effective_history(
        self, lines: Sequence[str], turn_messages: list[ModelMessage | None],
        player_name: str, conversation_id: str,
    ) -> _MessageList:
        summary = self._latest_summary(lines[1:])
        if summary is None:
            return [m for m in turn_messages if m is not None]

        try:
            summary_prefix = list(
                ModelMessagesTypeAdapter.validate_python(summary.get("messages") or [])
            )
        except Exception:  # noqa: BLE001 - 摘要损坏时退回全量 turn
            logger.debug(
                "conversation_summary_invalid",
                player_name=player_name,
                conversation_id=conversation_id,
            )
            return [m for m in turn_messages if m is not None]

        kept = summary.get("kept_messages")
        covered = summary.get("covered_messages")
        if isinstance(covered, int) and not isinstance(covered, bool) and covered >= 0:
            # 绝对边界：摘要替换掉前 ``covered`` 条 turn 消息，其余原样保留。
            tail = turn_messages[covered:]
        elif isinstance(kept, int) and not isinstance(kept, bool) and kept >= 0:
            # 旧行无 covered_messages：退化为「末 kept 条」。
            tail = turn_messages[-kept:] if kept else []
        else:
            return [m for m in turn_messages if m is not None]
        history = summary_prefix + [m for m in tail if m is not None]
        # 绝不从孤立的工具结果开始；摘要前缀之后若残留半个工具配对会在此剥掉。
        while history and self._starts_with_tool_return(history[0]):
            history.pop(0)
        return history

    @staticmethod
    def _starts_with_tool_return(message: ModelMessage) -> bool:
        return bool(message.parts) and isinstance(message.parts[0], ToolReturnPart)

    def list(
        self,
        player_name: str,
        active_conversation_id: str | None = None,
    ) -> list[dict[str, object]]:
        entries: list[dict[str, object]] = []
        for path in self._conversation_ids(player_name):
            lines = self._read_lines(path)
            meta = self._read_meta(path, lines)
            if meta is None:
                continue
            conversation_id = str(meta.get("conversation_id") or path.stem)
            numeric_id = meta.get("numeric_id")
            turn_count = 0
            for line in lines[1:]:
                raw = _parse_line(line)
                if (
                    raw is not None
                    and raw.get("kind") == "turn"
                    and isinstance(raw.get("messages"), list)
                ):
                    turn_count += 1
            entries.append(
                {
                    "id": conversation_id,
                    "conversation_id": conversation_id,
                    "numeric_id": numeric_id,
                    "short_id": str(numeric_id) if numeric_id is not None else path.stem,
                    "title": str(meta.get("title") or ""),
                    "message_count": turn_count,
                    "is_active": conversation_id == active_conversation_id,
                    "updated_at": meta.get("updated_at"),
                }
            )
        entries.sort(key=lambda entry: str(entry.get("updated_at") or ""), reverse=True)
        return entries

    def get_meta(
        self, player_name: str, conversation_id: str
    ) -> dict[str, object] | None:
        path = self._conversation_path(player_name, conversation_id)
        meta = self._read_meta(path)
        if meta is None:
            return None
        return {
            "conversation_id": str(meta.get("conversation_id") or conversation_id),
            "numeric_id": meta.get("numeric_id"),
            "title": str(meta.get("title") or ""),
            "updated_at": meta.get("updated_at"),
        }

    def resolve_numeric(self, player_name: str, numeric_id: int) -> str | None:
        for path in self._conversation_ids(player_name):
            meta = self._read_meta(path)
            if meta is None:
                continue
            if meta.get("numeric_id") == numeric_id:
                return str(meta.get("conversation_id") or path.stem)
        return None

    def conversation_exists(self, player_name: str, conversation_id: str) -> bool:
        return self._conversation_path(player_name, conversation_id).is_file()

    def recent_turns(
        self, player_name: str, conversation_id: str, limit: int
    ) -> _TurnList:
        """Return the last ``limit`` turns without their full message payloads."""

        if not isinstance(limit, int) or limit <= 0:
            return []
        limit = min(limit, _MAX_RECENT_TURNS)
        turns: _TurnList = []
        for line in self._read_lines(
            self._conversation_path(player_name, conversation_id)
        )[1:]:
            raw = _parse_line(line)
            if (
                raw is None
                or raw.get("kind") != "turn"
                or not isinstance(raw.get("messages"), list)
            ):
                continue
            turns.append(
                {
                    "run_id": raw.get("run_id"),
                    "timestamp": raw.get("timestamp"),
                    "status": raw.get("status", "ok"),
                    "code": raw.get("code"),
                    "user": str(raw.get("user") or ""),
                    "assistant": str(raw.get("assistant") or ""),
                    "usage": raw.get("usage"),
                }
            )
        return turns[-limit:]


__all__ = ["ConversationStore"]
