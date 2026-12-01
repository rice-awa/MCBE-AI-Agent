"""新的对话历史存储（版本 2）。

磁盘布局::

    <root>/<safe_player>/<conversation_id>.json
    <root>/<safe_player>/saved/<session_id>.json

文件形状::

    {"version": 2, "player_name": ..., "conversation_id": ...,
     "title": ..., "created_at": ..., "updated_at": ...,
     "messages": [<ModelMessagesTypeAdapter JSON>]}

旧 history 路径/格式不读取、不迁移；版本不是 2 的文件一律视为不存在。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    UserPromptPart,
)

_FORMAT_VERSION = 2
_TITLE_LIMIT = 30
_MAX_SEGMENT_LENGTH = 120

_EntryList = list[dict[str, object]]
_MessageList = list[ModelMessage]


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


def _short_id(value: str) -> str:
    return value[:8] if len(value) > 8 else value


def _content_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        chunks: list[str] = []
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            else:
                text = getattr(item, "text", None)
                chunks.append(text if isinstance(text, str) else str(item))
        return " ".join(chunks)
    return ""


def _first_user_text(messages: Sequence[ModelMessage]) -> str:
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if isinstance(part, UserPromptPart):
                text = _content_text(part.content).strip()
                if text:
                    return text.replace("\n", " ")
    return ""


def _truncate_title(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= _TITLE_LIMIT:
        return text
    return text[:_TITLE_LIMIT] + "…"


class ConversationStore:
    """新格式的对话与快照存储；所有方法都是同步文件操作。"""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    # -- 路径 -------------------------------------------------------------
    @property
    def root(self) -> Path:
        return self._root

    def ensure_root(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)

    def _player_dir(self, player_name: str) -> Path:
        return self._root / _safe_segment(player_name)

    def _conversation_path(self, player_name: str, conversation_id: str) -> Path:
        return self._player_dir(player_name) / f"{_safe_segment(conversation_id)}.json"

    def _saved_dir(self, player_name: str) -> Path:
        return self._player_dir(player_name) / "saved"

    def _saved_path(self, player_name: str, session_id: str) -> Path:
        return self._saved_dir(player_name) / f"{_safe_segment(session_id)}.json"

    def conversation_exists(self, player_name: str, conversation_id: str) -> bool:
        return self._conversation_path(player_name, conversation_id).is_file()

    # -- 读写 -------------------------------------------------------------
    @staticmethod
    def _load_doc(path: Path) -> tuple[dict[str, Any], list[ModelMessage]] | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or raw.get("version") != _FORMAT_VERSION:
            return None
        raw_messages = raw.get("messages")
        if not isinstance(raw_messages, list):
            return None
        try:
            messages = ModelMessagesTypeAdapter.validate_python(raw_messages)
        except Exception:  # noqa: BLE001 - 损坏文件视为不存在
            return None
        return raw, messages

    @staticmethod
    def _write_doc(path: Path, doc: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temporary, path)

    def _derive_title(
        self, messages: Sequence[ModelMessage], player_name: str, conversation_id: str
    ) -> str:
        text = _first_user_text(messages)
        if text:
            return _truncate_title(text)
        try:
            count = len(list(self._player_dir(player_name).glob("*.json")))
        except OSError:
            count = 0
        return f"对话 {count + 1}"

    # -- 对话 -------------------------------------------------------------
    def load(self, player_name: str, conversation_id: str) -> list[ModelMessage]:
        loaded = self._load_doc(self._conversation_path(player_name, conversation_id))
        if loaded is None:
            return []
        return loaded[1]

    def save(
        self,
        player_name: str,
        conversation_id: str,
        messages: Sequence[ModelMessage],
        title: str | None = None,
    ) -> None:
        path = self._conversation_path(player_name, conversation_id)
        loaded = self._load_doc(path)
        existing: dict[str, Any] = loaded[0] if loaded is not None else {}
        now = _now_iso()
        resolved_title = (
            title
            or existing.get("title")
            or self._derive_title(messages, player_name, conversation_id)
        )
        doc: dict[str, Any] = {
            "version": _FORMAT_VERSION,
            "player_name": player_name,
            "conversation_id": conversation_id,
            "title": resolved_title,
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
            "messages": ModelMessagesTypeAdapter.dump_python(
                list(messages), mode="json"
            ),
        }
        self._write_doc(path, doc)

    def list(
        self,
        player_name: str,
        active_conversation_id: str | None = None,
    ) -> _EntryList:
        directory = self._player_dir(player_name)
        try:
            paths = sorted(directory.glob("*.json"))
        except OSError:
            return []

        entries: list[dict[str, object]] = []
        for path in paths:
            loaded = self._load_doc(path)
            if loaded is None:
                continue
            doc, messages = loaded
            conversation_id = str(doc.get("conversation_id") or path.stem)
            entries.append(
                {
                    "id": conversation_id,
                    "short_id": _short_id(conversation_id),
                    "title": str(
                        doc.get("title")
                        or self._derive_title(messages, player_name, conversation_id)
                    ),
                    "message_count": len(messages),
                    "is_active": conversation_id == active_conversation_id,
                    "updated_at": doc.get("updated_at"),
                }
            )
        entries.sort(key=lambda entry: str(entry.get("updated_at") or ""), reverse=True)
        return entries

    def delete(self, player_name: str, conversation_id: str) -> None:
        try:
            self._conversation_path(player_name, conversation_id).unlink(missing_ok=True)
        except OSError:
            return

    def clear(self, player_name: str, conversation_id: str) -> None:
        self.save(player_name, conversation_id, [])

    # -- 已保存会话 -------------------------------------------------------
    def save_session(
        self,
        player_name: str,
        conversation_id: str,
        session_id: str | None = None,
        title: str | None = None,
    ) -> dict[str, object]:
        resolved_session_id = session_id or f"s-{uuid4().hex[:8]}"
        messages = self.load(player_name, conversation_id)
        path = self._saved_path(player_name, resolved_session_id)
        loaded = self._load_doc(path)
        existing: dict[str, Any] = loaded[0] if loaded is not None else {}
        now = _now_iso()
        resolved_title = (
            title
            or existing.get("title")
            or self._derive_title(messages, player_name, conversation_id)
        )
        doc: dict[str, Any] = {
            "version": _FORMAT_VERSION,
            "player_name": player_name,
            "conversation_id": conversation_id,
            "session_id": resolved_session_id,
            "title": resolved_title,
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
            "messages": ModelMessagesTypeAdapter.dump_python(
                list(messages), mode="json"
            ),
        }
        self._write_doc(path, doc)
        return {
            "session_id": resolved_session_id,
            "short_id": _short_id(resolved_session_id),
            "conversation_id": conversation_id,
            "title": resolved_title,
            "message_count": len(messages),
            "saved_at": now,
        }

    def list_saved(self, player_name: str) -> _EntryList:
        directory = self._saved_dir(player_name)
        try:
            paths = sorted(directory.glob("*.json"))
        except OSError:
            return []

        entries: list[dict[str, object]] = []
        for path in paths:
            loaded = self._load_doc(path)
            if loaded is None:
                continue
            doc, messages = loaded
            session_id = str(doc.get("session_id") or path.stem)
            entries.append(
                {
                    "session_id": session_id,
                    "short_id": _short_id(session_id),
                    "conversation_id": doc.get("conversation_id"),
                    "title": str(doc.get("title") or session_id),
                    "message_count": len(messages),
                    "saved_at": doc.get("updated_at"),
                }
            )
        entries.sort(key=lambda entry: str(entry.get("saved_at") or ""), reverse=True)
        return entries

    def load_saved(
        self, player_name: str, session_id: str
    ) -> _MessageList:
        loaded = self._load_doc(self._saved_path(player_name, session_id))
        if loaded is None:
            return []
        return loaded[1]

    def saved_exists(self, player_name: str, session_id: str) -> bool:
        return self._saved_path(player_name, session_id).is_file()

    def delete_saved(self, player_name: str, session_id: str) -> None:
        try:
            self._saved_path(player_name, session_id).unlink(missing_ok=True)
        except OSError:
            return


__all__ = ["ConversationStore"]
