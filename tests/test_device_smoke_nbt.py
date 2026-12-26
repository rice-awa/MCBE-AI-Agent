"""``device_smoke.patch_level_dat`` 的离线契约测试。

不依赖设备：用最小 little-endian Bedrock NBT 构造 level.dat，验证：

- Beta APIs 实验键 ``gametest`` 被写进 ``experiments`` 复合标签；
- ``commandsEnabled`` 被置 1（``/wsserver`` 需要作弊）；
- 幂等；
- 空 experiments / 缺失 experiments 的行为。
"""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "smoke"))

import device_smoke  # noqa: E402


def _tag(tag: int, name: str, payload: bytes) -> bytes:
    raw = name.encode("utf-8")
    return bytes([tag]) + struct.pack("<H", len(raw)) + raw + payload


def _level(experiments_payload: bytes | None) -> bytes:
    children = _tag(1, "commandsEnabled", b"\x00")
    if experiments_payload is not None:
        children += _tag(10, "experiments", experiments_payload + b"\x00")
    level_name = "测试".encode()
    children += _tag(8, "LevelName", struct.pack("<H", len(level_name)) + level_name)
    root = _tag(10, "", children + b"\x00")
    return struct.pack("<II", 10, len(root)) + root


def _flags() -> bytes:
    return (_tag(1, "experiments_ever_used", b"\x00")
            + _tag(1, "saved_with_toggled_experiments", b"\x00"))


def _parse_root(data: bytes) -> dict[str, object]:
    class Reader:
        def __init__(self) -> None:
            self.pos = 8

        def u8(self) -> int:
            value = data[self.pos]
            self.pos += 1
            return value

        def take(self, count: int) -> bytes:
            value = data[self.pos:self.pos + count]
            self.pos += count
            return value

        def u16(self) -> int:
            return struct.unpack("<H", self.take(2))[0]

        def i32(self) -> int:
            return struct.unpack("<i", self.take(4))[0]

        def i64(self) -> int:
            return struct.unpack("<q", self.take(8))[0]

        def string(self) -> str:
            return self.take(self.u16()).decode("utf-8")

    reader = Reader()

    def payload(tag: int) -> object:
        if tag == 1:
            return reader.u8()
        if tag == 2:
            return struct.unpack("<h", reader.take(2))[0]
        if tag == 3:
            return reader.i32()
        if tag == 4:
            return reader.i64()
        if tag == 5:
            return struct.unpack("<f", reader.take(4))[0]
        if tag == 6:
            return struct.unpack("<d", reader.take(8))[0]
        if tag == 7:
            return reader.take(reader.i32())
        if tag == 8:
            return reader.string()
        if tag == 9:
            element = reader.u8()
            return [payload(element) for _ in range(reader.i32())]
        if tag == 10:
            compound: dict[str, object] = {}
            while True:
                child_tag = reader.u8()
                if child_tag == 0:
                    return compound
                name = reader.string()
                compound[name] = payload(child_tag)
        raise AssertionError(f"unexpected tag {tag}")

    root_tag = reader.u8()
    assert reader.string() == ""
    root = payload(root_tag)
    assert isinstance(root, dict)
    assert reader.pos == len(data)
    return root


def test_enables_gametest_and_cheats_idempotently() -> None:
    patched, changes = device_smoke.patch_level_dat(_level(_flags()))
    assert "add gametest=1" in changes

    root = _parse_root(patched)
    assert root["commandsEnabled"] == 1
    assert "gametest" not in root, "gametest 必须位于 experiments 内，而不是根 compound"
    assert root["experiments"] == {
        "experiments_ever_used": 1,
        "saved_with_toggled_experiments": 1,
        "gametest": 1,
    }

    again, again_changes = device_smoke.patch_level_dat(patched)
    assert again_changes == []
    assert again == patched


def test_empty_experiments_gets_all_flags() -> None:
    patched, _ = device_smoke.patch_level_dat(_level(b""))
    assert _parse_root(patched)["experiments"] == {
        "experiments_ever_used": 1,
        "saved_with_toggled_experiments": 1,
        "gametest": 1,
    }


def test_missing_experiments_is_rejected() -> None:
    with pytest.raises(device_smoke.SmokeError):
        device_smoke.patch_level_dat(_level(None))


def test_latest_connection_id_uses_time_window(tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "app.log"
    log.write_text(
        "2026-12-06T00:00:01.000000Z [info] connection_created [x] connection_id=old\n"
        "2026-12-06T00:00:02.000000Z [info] connection_created [x] connection_id=new\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(device_smoke, "_log_dir", lambda: tmp_path)
    assert device_smoke._latest_connection_id("2026-12-06T00:00:00.000000Z") == "new"
    assert device_smoke._latest_connection_id("2026-12-07T00:00:00.000000Z") is None


def test_wait_reply_filters_connection_and_counts_chunks(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = tmp_path / "websocket.log"
    events = [
        ("2026-12-06T00:00:00.500000Z", "A", "command", "command_reply"),
        ("2026-12-06T00:00:00.600000Z", "A", "🔧 get_player_snapshot", "agent_notice"),
        ("2026-12-06T00:00:00.700000Z", "A", "思考", "agent_notice_chunked"),
        ("2026-12-06T00:00:00.800000Z", "B", "调用失败", "agent_error"),
        ("2026-12-06T00:00:01.000000Z", "A", "a1", "agent"),
        ("2026-12-06T00:00:01.500000Z", "B", "b1", "agent"),
        ("2026-12-06T00:00:02.000000Z", "A", "a2", "agent_chunked"),
    ]
    with raw.open("w", encoding="utf-8") as handle:
        for timestamp, conn, text, source in events:
            payload = json.dumps({"rawtext": [{"text": text}]})
            handle.write(json.dumps({
                "timestamp": timestamp,
                "event": "websocket_response_sent",
                "command_type": "tellraw",
                "source": source,
                "connection_id": conn,
                "command_line": f"tellraw p {payload}",
            }, ensure_ascii=False) + "\n")
    monkeypatch.setattr(device_smoke, "_raw_log_path", lambda: raw)

    reply = device_smoke.wait_reply(
        "2026-12-06T00:00:00.000000Z", timeout=2, quiet=0.1, connection_id="A"
    )
    assert reply is not None
    first_ts, last_ts, text, chunks = reply
    assert chunks == 2
    assert "command" not in text
    assert last_ts > first_ts
    assert text == "a1a2"
