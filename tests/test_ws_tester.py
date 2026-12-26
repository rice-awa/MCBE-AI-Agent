"""在不连接游戏的情况下核对原生探针的两个字节口径和回执。"""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from websockets.asyncio.server import ServerConnection

from tools.tools_ws_tester import InteractiveWSTester


@pytest.mark.parametrize("kind", ["tellraw", "scriptevent"])
def test_probe_separates_command_and_ws_bytes(kind: str) -> None:
    for size in (427, 428):
        compact = InteractiveWSTester._probe_payload(kind, size, None)
        padded = InteractiveWSTester._probe_payload(kind, size, 768)
        line = json.loads(compact)["body"]["commandLine"]
        assert line == json.loads(padded)["body"]["commandLine"]
        assert line.startswith(f"{kind} ")
        assert len(line.encode()) == size
        assert len(compact.encode()) < len(padded.encode()) == 768


async def test_probe_checks_entire_range_before_sending(tmp_path: Path) -> None:
    tester = InteractiveWSTester("127.0.0.1", 0, str(tmp_path))
    tester.client = AsyncMock(spec=ServerConnection)
    frame = tester._probe_payload("tellraw", 427, None)
    with pytest.raises(ValueError, match="WS JSON"):
        await tester._cmd_probe(["probe", "tellraw", "427", "428", str(len(frame.encode()))])
    tester.client.send.assert_not_called()


async def test_native_probe_stops_on_rejection_and_reports_bytes(tmp_path: Path) -> None:
    tester = InteractiveWSTester("127.0.0.1", 0, str(tmp_path), negotiate=False)
    sent = []

    async def respond(payload: str) -> None:
        request = json.loads(payload)
        sent.append(request["body"]["commandLine"])
        tester._handle_command_response(request["header"], {"statusCode": 0 if len(sent) == 1 else -1})

    client = AsyncMock(spec=ServerConnection)
    client.send.side_effect = respond
    tester.client = client
    await tester._cmd_probe(["probe", "scriptevent", "427", "430", "768"])
    assert [len(line.encode()) for line in sent] == [427, 428]
    assert all(line.startswith("scriptevent tester:probe ") for line in sent)
    assert [r.result for r in tester.test_records] == ["success", "failed"]
    tester._generate_report()
    report = next(tmp_path.glob("report_*.md")).read_text(encoding="utf-8")
    assert "| scriptevent | 427 | 768 |" in report
    assert "| scriptevent | 428 | 768 |" in report


async def test_disconnect_during_probe_is_not_an_ack_timeout(tmp_path: Path) -> None:
    tester = InteractiveWSTester("127.0.0.1", 0, str(tmp_path), negotiate=False)
    client = AsyncMock(spec=ServerConnection)

    async def receive() -> AsyncIterator[str]:
        yield "{}"
        await sent.wait()

    async def send(payload: str) -> None:
        if "commandLine" in payload:
            sent.set()

    sent = asyncio.Event()
    client.send.side_effect = send
    client.__aiter__.side_effect = receive
    async with asyncio.timeout(2):
        await asyncio.gather(
            tester._handle_client(client),
            tester._cmd_probe(["probe", "tellraw", "427", "428", "768"]),
        )
    record, = tester.test_records
    assert record.error_msg == "连接断开，未收到回执"
    assert "超时" not in tester.log_file.read_text(encoding="utf-8")


async def test_v2_tester_fragments_with_host_budget(tmp_path: Path) -> None:
    tester = InteractiveWSTester("127.0.0.1", 0, str(tmp_path))
    tester._v2_state = "ready"
    tester._v2_epoch = "test"
    sizes = []

    async def respond(payload: str) -> None:
        request = json.loads(payload)
        line = request["body"]["commandLine"]
        sizes.append(len(line.encode()))
        tester._handle_command_response(request["header"], {"statusCode": 0})
        index, count = line.split("|", 3)[2].split("/")
        if index == count:
            future, = tester._v2_responses.values()
            future.set_result({"result": {}})

    client = AsyncMock(spec=ServerConnection)
    client.send.side_effect = respond
    tester.client = client
    outcome = await tester._send_v2_request("中文😀" * 100, timeout=1)
    assert outcome.success and len(sizes) > 1
    assert max(sizes) <= 400
