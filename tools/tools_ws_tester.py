"""
MCBE WebSocket 发包压力测试程序（MCBEWS/2 适配版）

角色：本工具是“假 Host”（WebSocket 服务端）。在 Minecraft 中执行
``/wsserver <本机 IP>:8081`` 让游戏连入，然后在本工具的控制台发包测试。

两种发包模式：

* ``tellraw``（默认）：发送原生 ``tellraw`` commandRequest，按
  ``commandResponse`` 确认，测量 WS payload 与 commandLine 字节数。
* ``scriptevent``：先完成 MCBEWS/2 协商，再把逻辑 request 分片为
  ``scriptevent mcbews:packet_v2`` 载体帧；以 Addon 通过
  ``MCBEWS_BRIDGE`` 返回的上行响应确认收到。需要世界内已加载配套 Addon。

隔离世界中可用 ``probe tellraw 427 428 768`` 固定 WS JSON 为 768 B，
逐字节改变完整 commandLine。换成 ``probe scriptevent 427 428 768`` 测原生
单条命令（只看 commandResponse，不代表 Addon 收到）。临界值可能使世界断开。
交互命令见控制台 ``help``。日志与 Markdown 报告写入 ``--log-dir``。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from mcbe_ws_sdk.profiles.mcbews_v2.codec import MANIFEST, encode
from mcbe_ws_sdk.profiles.mcbews_v2.transport import PREFIX, ReassemblyPool, fragment
from mcbe_ws_sdk.protocol.minecraft import MinecraftCommand, MinecraftSubscribe
from websockets.asyncio.server import ServerConnection, serve

_NEGOTIATION = MANIFEST["negotiation"]
_CARRIER_EVENT = str(MANIFEST["carrier"]["event"])
_TRUSTED_PLAYER = str(MANIFEST["carrier"]["trusted_player"])
_HELLO_PREFIX = str(_NEGOTIATION["hello_prefix"])
_RESPONSE_PREFIX = str(_NEGOTIATION["response_prefix"])
_CONFIRM_PREFIX = str(_NEGOTIATION["confirm_prefix"])
_REFRESH_PREFIX = str(_NEGOTIATION["refresh_prefix"])
_VERSION_TOKEN = str(_NEGOTIATION["version_number"])
_CONNECTION_KEY = "tester"
_COMMAND_BUDGET = 400

# 这些错误码表示 Addon 没有成功接收/解码载体帧；其余错误（如
# UNSUPPORTED_METHOD）说明请求已经到达 Addon，只是没有对应能力。
_REJECT_CODES = frozenset(
    {
        "MALFORMED_JSON",
        "UNSUPPORTED_VERSION",
        "INVALID_MESSAGE",
        "LIMIT_EXCEEDED",
        "INVALID_FRAGMENT",
        "FRAGMENT_CONFLICT",
    }
)


@dataclass
class SendOutcome:
    """一次发包（一个逻辑消息或一个原生命令）的结果。"""

    success: bool
    frames: int = 1
    logical_bytes: int | None = None
    payload_bytes: int = 0
    command_line_bytes: int = 0
    error: str | None = None


@dataclass
class SessionStats:
    sent_packets: int = 0
    sent_bytes: int = 0
    sent_command_line_bytes: int = 0
    max_payload_bytes: int = 0
    max_command_line_bytes: int = 0
    last_payload_bytes: int = 0
    last_command_line_bytes: int = 0
    last_failed_payload_bytes: int | None = None
    last_failed_command_line_bytes: int | None = None
    max_success_payload_bytes: int = 0
    max_success_command_line_bytes: int = 0
    # MCBEWS/2 逻辑消息统计
    sent_logical_messages: int = 0
    sent_carrier_frames: int = 0
    max_logical_bytes: int = 0
    last_logical_bytes: int = 0
    max_success_logical_bytes: int = 0
    last_failed_logical_bytes: int | None = None
    last_v2_error: str | None = None
    disconnected: bool = False
    disconnect_reason: str | None = None
    last_command_error: str | None = None


@dataclass
class TestRecord:
    """单次测试记录"""

    timestamp: str
    test_type: str  # burst / sweep / auto / probe
    packet_mode: str
    parameters: dict[str, Any]
    result: str  # success / failed / partial
    actual_packets: int
    duration: float
    pps: float
    actual_frames: int = 0
    error_msg: str | None = None
    details: list[dict[str, Any]] | None = None


class InteractiveWSTester:
    def __init__(
        self,
        host: str,
        port: int,
        log_dir: str = "test_logs",
        *,
        packet_mode: str = "tellraw",
        negotiate: bool = True,
        no_fragment: bool = False,
        negotiation_timeout: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        self.client: ServerConnection | None = None
        self.stats = SessionStats()
        self._client_connected = asyncio.Event()
        self._stop = asyncio.Event()

        self._packet_mode = packet_mode
        self._negotiate_enabled = negotiate
        self._no_fragment = no_fragment
        self._negotiation_timeout = negotiation_timeout

        # ---------- commandRequest 确认跟踪 ----------
        self._pending_acks: dict[str, asyncio.Event] = {}
        self._ack_results: dict[str, bool] = {}

        # ---------- MCBEWS/2 状态 ----------
        self._v2_state = "pending" if negotiate else "disabled"
        self._v2_error: str | None = None
        self._v2_attempt: str | None = None
        self._v2_epoch: str | None = None
        self._v2_features: frozenset[str] = frozenset()
        self._v2_sequence = 0
        self._v2_challenge: asyncio.Future[tuple[str, frozenset[str]]] | None = None
        self._v2_settled = asyncio.Event()
        self._v2_pool = ReassemblyPool()
        self._v2_responses: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._lease_future: asyncio.Future[None] | None = None
        self._v2_task: asyncio.Task[None] | None = None
        self._lease_task: asyncio.Task[None] | None = None

        # 日志与报告
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(exist_ok=True)
        self.session_start = datetime.now()
        self.test_records: list[TestRecord] = []

        self.log_file = self.log_dir / f"session_{self.session_start.strftime('%Y%m%d_%H%M%S')}.log"
        self._log(f"=== MCBE 压力测试会话开始 === {self.session_start.isoformat()}")
        self._log(f"服务地址: ws://{host}:{port}")
        self._log(
            f"发包模式: {self._packet_mode}; MCBEWS/2 协商: "
            f"{'启用' if negotiate else '禁用'}; 分片: {'关闭' if no_fragment else '开启'}"
        )

    # ==================== 日志与工具 ====================
    def _log(self, msg: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        with open(self.log_file, "a", encoding="utf-8") as f:
            f.write(f"[{timestamp}] {msg}\n")

    @staticmethod
    def _get_payload_metrics(payload: str) -> tuple[int, int]:
        payload_bytes = len(payload.encode("utf-8"))
        try:
            data = json.loads(payload)
            command_line = data.get("body", {}).get("commandLine", "")
        except (json.JSONDecodeError, AttributeError):
            command_line = ""
        return payload_bytes, len(command_line.encode("utf-8"))

    @staticmethod
    def _format_bytes(size: int) -> str:
        value = float(size)
        for unit in ["B", "KB", "MB", "GB"]:
            if value < 1024.0:
                return f"{value:.1f} {unit}"
            value /= 1024.0
        return f"{value:.1f} TB"

    # ==================== 连接处理 ====================
    async def start(self) -> None:
        async with serve(self._handle_client, self.host, self.port, ping_interval=None):
            print(f"[tester] 服务已启动: ws://{self.host}:{self.port}")
            print(f"[tester] 日志文件: {self.log_file}")
            print(f"[tester] 发包模式: {self._packet_mode}")
            print("[tester] 等待 MCBE 客户端连接...\n")
            await self._run_console()

    async def _handle_client(self, ws: ServerConnection) -> None:
        self.client = ws
        self.stats = SessionStats()
        self._reset_v2()
        self._client_connected.set()

        await ws.send('{"Result":"true"}')
        await ws.send(MinecraftSubscribe.player_message().model_dump_json(exclude_none=True))
        self._log("客户端已连接")
        print("\n[tester] 客户端已连接，可执行发包测试。")
        if self._negotiate_enabled:
            self._v2_task = asyncio.create_task(self._negotiate(), name="v2-negotiate")

        try:
            async for msg in ws:
                if not isinstance(msg, str):
                    continue
                if len(msg) < 512:
                    print(f"[recv] {msg}")  # 短消息直接打印，长消息不刷屏
                self._handle_incoming(msg)
        except Exception as exc:
            self.stats.disconnected = True
            self.stats.disconnect_reason = str(exc)
            self._log(f"客户端断开: {exc}")
            print(f"\n[tester] 客户端断开: {exc}")
        finally:
            self._cancel_v2()
            self.client = None
            self._client_connected.clear()
            # 掉线本身是测量结果。唤醒等待者，不把它记成稍后的回执超时。
            for event in self._pending_acks.values():
                event.set()

    def _handle_incoming(self, raw: str) -> None:
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return
        if not isinstance(data, dict):
            return
        header = data.get("header", {})
        body = data.get("body", {})
        if not isinstance(header, dict) or not isinstance(body, dict):
            return
        purpose = header.get("messagePurpose")
        if purpose == "commandResponse":
            self._handle_command_response(header, body)
            return
        if purpose == "event":
            event_name = header.get("EventName") or header.get("eventName")
            if event_name == "PlayerMessage":
                sender = body.get("sender", "")
                message = body.get("message", "")
                if isinstance(sender, str) and isinstance(message, str):
                    self._handle_player_message(sender, message)

    def _handle_command_response(self, header: dict[str, Any], body: dict[str, Any]) -> None:
        request_id = header.get("requestId")
        if not isinstance(request_id, str) or request_id not in self._pending_acks:
            return
        status = body.get("statusCode", 0)
        success = isinstance(status, (int, float)) and status >= 0
        self._ack_results[request_id] = success
        if not success:
            self.stats.last_command_error = str(body.get("statusMessage", "未知命令错误"))
            self._log(
                f"命令 {request_id} 失败: {self.stats.last_command_error}, "
                f"payload={self.stats.last_payload_bytes}B, "
                f"commandLine={self.stats.last_command_line_bytes}B"
            )
            print(
                f"[tester] ⚠️ 命令错误: {self.stats.last_command_error} "
                f"(payload={self.stats.last_payload_bytes}B, "
                f"commandLine={self.stats.last_command_line_bytes}B)"
            )
        self._pending_acks[request_id].set()

    def _handle_player_message(self, sender: str, message: str) -> None:
        if sender != _TRUSTED_PLAYER:
            return
        if message.startswith(f"{_RESPONSE_PREFIX}|"):
            self._handle_negotiation(message)
            return
        if not message.startswith(f"{PREFIX}|"):
            return
        try:
            decoded = self._v2_pool.receive(_CONNECTION_KEY, sender, message, "up")
        except Exception as exc:
            self._log(f"V2 上行帧被拒绝: {exc}")
            return
        if decoded is None:
            return
        if decoded.get("kind") != "response":
            return
        request_id = decoded.get("id")
        future = self._v2_responses.get(request_id) if isinstance(request_id, str) else None
        if future is not None and not future.done():
            future.set_result(decoded)

    # ==================== MCBEWS/2 协商 ====================
    def _reset_v2(self) -> None:
        self._v2_state = "pending" if self._negotiate_enabled else "disabled"
        self._v2_error = None
        self._v2_attempt = None
        self._v2_epoch = None
        self._v2_features = frozenset()
        self._v2_sequence = 0
        self._v2_challenge = asyncio.get_running_loop().create_future()
        self._v2_settled = asyncio.Event()
        self._v2_pool = ReassemblyPool()
        self._v2_responses.clear()
        self._lease_future = None
        self._v2_task = None
        self._lease_task = None

    async def _negotiate(self) -> None:
        attempt = uuid.uuid4().hex[:24]
        self._v2_attempt = attempt
        self._v2_state = "negotiating"
        self._log(f"开始 MCBEWS/2 协商: attempt={attempt}")
        try:
            await self._send_control(f"{_HELLO_PREFIX}|{attempt}")
            if self._v2_challenge is None:
                raise RuntimeError("协商状态未初始化")
            epoch, features = await asyncio.wait_for(self._v2_challenge, self._negotiation_timeout)
            self._v2_epoch = epoch
            self._v2_features = features
            await self._send_control(f"{_CONFIRM_PREFIX}|{attempt}|{epoch}")
            await asyncio.wait_for(self._v2_settled.wait(), self._negotiation_timeout)
            if self._v2_state != "ready":
                return
            self._lease_task = asyncio.create_task(self._lease_loop(), name="v2-lease")
        except TimeoutError:
            self._fail_negotiation("NEGOTIATION_TIMEOUT")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail_negotiation(f"NEGOTIATION_ERROR: {exc}")

    def _handle_negotiation(self, frame: str) -> None:
        parts = frame.split("|")
        if not parts or parts[0] != _RESPONSE_PREFIX:
            return
        if len(parts) == 3 and parts[2] == "lease":
            if (
                parts[1] == self._v2_epoch
                and self._lease_future is not None
                and not self._lease_future.done()
            ):
                self._lease_future.set_result(None)
            return
        if len(parts) == 4 and parts[1] == self._v2_attempt and parts[2:] == ["-", "busy"]:
            self._fail_negotiation("NEGOTIATION_BUSY")
            return
        if len(parts) == 5 and parts[1] == self._v2_attempt:
            epoch, version, tokens = parts[2], parts[3], parts[4]
            if version != _VERSION_TOKEN:
                self._fail_negotiation("UNSUPPORTED_PROTOCOL")
                return
            features = frozenset(tokens.split(",")) if tokens else frozenset()
            if self._v2_challenge is not None and not self._v2_challenge.done():
                self._v2_challenge.set_result((epoch, features))
            return
        if len(parts) == 4 and parts[3] == "ready" and parts[2] == self._v2_epoch:
            if self._v2_state == "ready":
                return
            self._v2_state = "ready"
            self._v2_settled.set()
            feature_text = ",".join(sorted(self._v2_features)) or "-"
            self._log(f"MCBEWS/2 协商完成: epoch={self._v2_epoch}, features={feature_text}")
            print(
                f"\n[tester] ✅ MCBEWS/2 已就绪 (epoch={self._v2_epoch}, features={feature_text})"
            )

    def _fail_negotiation(self, reason: str) -> None:
        if self._v2_state in {"ready", "failed"}:
            return
        self._v2_state = "failed"
        self._v2_error = reason
        self._v2_settled.set()
        if self._v2_challenge is not None and not self._v2_challenge.done():
            self._v2_challenge.set_exception(RuntimeError(reason))
        self._log(f"MCBEWS/2 协商失败: {reason}")
        print(f"\n[tester] ⚠️ MCBEWS/2 协商失败: {reason}（tellraw 模式仍可用）")

    async def _lease_loop(self) -> None:
        interval = float(_NEGOTIATION["refresh_ms"]) / 1000.0
        try:
            while self.client is not None and self._v2_state == "ready":
                await asyncio.sleep(interval)
                if self.client is None or self._v2_state != "ready":
                    return
                future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                self._lease_future = future
                await self._send_control(f"{_REFRESH_PREFIX}|{self._v2_epoch}")
                try:
                    await asyncio.wait_for(future, 5.0)
                except TimeoutError:
                    self._v2_state = "failed"
                    self._v2_error = "LEASE_TIMEOUT"
                    self._v2_settled.set()
                    self._log("MCBEWS/2 lease 未确认，会话已失效")
                    print("\n[tester] ⚠️ MCBEWS/2 lease 未确认，scriptevent 模式不可用")
                    return
                finally:
                    self._lease_future = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._v2_state = "failed"
            self._v2_error = f"LEASE_ERROR: {exc}"
            self._v2_settled.set()
            self._log(f"MCBEWS/2 lease 异常: {exc}")
            print(f"\n[tester] ⚠️ MCBEWS/2 lease 异常: {exc}")

    async def _send_control(self, content: str) -> None:
        if self.client is None:
            raise RuntimeError("客户端未连接")
        command = MinecraftCommand.create_scriptevent(content, str(_NEGOTIATION["event"]))
        command.header.requestId = str(uuid.uuid4())
        await self.client.send(command.model_dump_json(exclude_none=True))

    def _cancel_v2(self) -> None:
        for task in (self._v2_task, self._lease_task):
            if task is not None and not task.done():
                task.cancel()
        self._v2_task = None
        self._lease_task = None
        if self._v2_challenge is not None and not self._v2_challenge.done():
            self._v2_challenge.cancel()
        for future in self._v2_responses.values():
            if not future.done():
                future.cancel()
        self._v2_responses.clear()
        if self._negotiate_enabled:
            self._v2_state = "disconnected"
            self._v2_error = "连接已断开"
            self._v2_settled.set()

    async def _wait_v2_ready(self) -> None:
        if not self._negotiate_enabled:
            raise RuntimeError("scriptevent 模式需要 MCBEWS/2 协商（不要使用 --no-negotiate）")
        if self.client is None:
            raise RuntimeError("客户端未连接")
        if self._v2_state == "ready":
            return
        if self._v2_state in {"failed", "disconnected"}:
            raise RuntimeError(f"MCBEWS/2 不可用 ({self._v2_state}): {self._v2_error}")
        print("[tester] 等待 MCBEWS/2 协商完成...")
        await self._v2_settled.wait()
        if self._v2_state != "ready":
            raise RuntimeError(f"MCBEWS/2 不可用 ({self._v2_state}): {self._v2_error}")

    # ==================== 命令发送与确认 ====================
    async def _send_command(self, request_id: str, payload: str, *, timeout: float) -> SendOutcome:
        payload_bytes, command_line_bytes = self._get_payload_metrics(payload)
        self.stats.last_payload_bytes = payload_bytes
        self.stats.last_command_line_bytes = command_line_bytes
        self.stats.max_payload_bytes = max(self.stats.max_payload_bytes, payload_bytes)
        self.stats.max_command_line_bytes = max(
            self.stats.max_command_line_bytes, command_line_bytes
        )

        if self.client is None:
            return SendOutcome(
                False,
                payload_bytes=payload_bytes,
                command_line_bytes=command_line_bytes,
                error="客户端未连接",
            )

        event = asyncio.Event()
        self._pending_acks[request_id] = event
        try:
            await self.client.send(payload)
            self.stats.sent_packets += 1
            self.stats.sent_bytes += payload_bytes
            self.stats.sent_command_line_bytes += command_line_bytes
        except Exception as exc:
            self.stats.last_failed_payload_bytes = payload_bytes
            self.stats.last_failed_command_line_bytes = command_line_bytes
            self._pending_acks.pop(request_id, None)
            self._ack_results.pop(request_id, None)
            return SendOutcome(
                False,
                payload_bytes=payload_bytes,
                command_line_bytes=command_line_bytes,
                error=str(exc),
            )

        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            ack = self._ack_results.get(request_id)
            success = ack is True
            error = None
            if success:
                self.stats.max_success_payload_bytes = max(
                    self.stats.max_success_payload_bytes, payload_bytes
                )
                self.stats.max_success_command_line_bytes = max(
                    self.stats.max_success_command_line_bytes, command_line_bytes
                )
            else:
                error = "连接断开，未收到回执" if ack is None else self.stats.last_command_error
                self.stats.last_failed_payload_bytes = payload_bytes
                self.stats.last_failed_command_line_bytes = command_line_bytes
            return SendOutcome(
                success,
                payload_bytes=payload_bytes,
                command_line_bytes=command_line_bytes,
                error=error,
            )
        except TimeoutError:
            self.stats.last_failed_payload_bytes = payload_bytes
            self.stats.last_failed_command_line_bytes = command_line_bytes
            self._log(
                f"命令 {request_id} 超时无响应, "
                f"payload={payload_bytes}B, commandLine={command_line_bytes}B"
            )
            return SendOutcome(
                False,
                payload_bytes=payload_bytes,
                command_line_bytes=command_line_bytes,
                error="commandResponse 超时",
            )
        finally:
            self._pending_acks.pop(request_id, None)
            self._ack_results.pop(request_id, None)

    async def _send_tellraw(self, text: str, *, timeout: float) -> SendOutcome:
        request_id = str(uuid.uuid4())
        command = MinecraftCommand.create_tellraw(text)
        command.header.requestId = request_id
        payload = command.model_dump_json(exclude_none=True)
        return await self._send_command(request_id, payload, timeout=timeout)

    async def _send_v2_request(self, text: str, *, timeout: float) -> SendOutcome:
        if self.client is None:
            return SendOutcome(False, error="客户端未连接")
        if self._v2_state != "ready" or self._v2_epoch is None:
            return SendOutcome(False, error=f"MCBEWS/2 未就绪: {self._v2_state}")

        # 逻辑编号与载体传输编号互相独立，各占一个序号（与 SDK 一致）。
        self._v2_sequence += 1
        logical_id = f"p.{self._v2_epoch}.{self._v2_sequence}"
        self._v2_sequence += 1
        transport_id = f"p.{self._v2_epoch}.{self._v2_sequence}"
        message: dict[str, Any] = {
            "v": "MCBEWS/2",
            "kind": "request",
            "id": logical_id,
            "method": "tester.echo",
            "params": {"text": text},
        }
        try:
            logical_wire = encode(message)
            logical_bytes = len(logical_wire.encode("utf-8"))
            if self._no_fragment:
                # 与 SDK fragment() 保持一致：把字面量 @ 编码成 JSON 转义，
                # 避免 Minecraft 的选择器展开。
                wire = logical_wire.replace("@", "\\u0040")
                frames = [f"{PREFIX}|{transport_id}|1/1|{wire}"]
            else:
                frames = fragment(
                    message, transport_id, "down", overrides={"command_bytes": _COMMAND_BUDGET}
                )
        except Exception as exc:
            return SendOutcome(False, error=f"V2 编码失败: {exc}")

        self.stats.last_logical_bytes = logical_bytes
        self.stats.max_logical_bytes = max(self.stats.max_logical_bytes, logical_bytes)

        response_future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._v2_responses[logical_id] = response_future
        sent_frames = 0
        total_payload_bytes = 0
        max_command_line_bytes = 0
        try:
            for frame in frames:
                command = MinecraftCommand.create_scriptevent(frame, _CARRIER_EVENT)
                request_id = str(uuid.uuid4())
                command.header.requestId = request_id
                payload = command.model_dump_json(exclude_none=True)
                outcome = await self._send_command(request_id, payload, timeout=timeout)
                if not outcome.success:
                    self.stats.last_failed_logical_bytes = logical_bytes
                    return SendOutcome(
                        False,
                        frames=sent_frames,
                        logical_bytes=logical_bytes,
                        payload_bytes=outcome.payload_bytes,
                        command_line_bytes=outcome.command_line_bytes,
                        error=outcome.error,
                    )
                sent_frames += 1
                total_payload_bytes += outcome.payload_bytes
                max_command_line_bytes = max(max_command_line_bytes, outcome.command_line_bytes)
            self.stats.sent_carrier_frames += sent_frames

            try:
                response = await asyncio.wait_for(response_future, timeout=timeout)
            except TimeoutError:
                self.stats.last_failed_logical_bytes = logical_bytes
                self.stats.last_command_error = "V2 上行响应超时"
                return SendOutcome(
                    False,
                    frames=sent_frames,
                    logical_bytes=logical_bytes,
                    payload_bytes=total_payload_bytes,
                    command_line_bytes=max_command_line_bytes,
                    error=self.stats.last_command_error,
                )
            except asyncio.CancelledError:
                if not response_future.cancelled():
                    raise
                self.stats.last_failed_logical_bytes = logical_bytes
                self.stats.last_command_error = "连接已断开"
                return SendOutcome(
                    False,
                    frames=sent_frames,
                    logical_bytes=logical_bytes,
                    payload_bytes=total_payload_bytes,
                    command_line_bytes=max_command_line_bytes,
                    error=self.stats.last_command_error,
                )

            error = response.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            if isinstance(code, str) and code in _REJECT_CODES:
                detail = str(error.get("message", "")) if isinstance(error, dict) else ""
                self.stats.last_failed_logical_bytes = logical_bytes
                self.stats.last_command_error = f"{code}: {detail}"
                return SendOutcome(
                    False,
                    frames=sent_frames,
                    logical_bytes=logical_bytes,
                    payload_bytes=total_payload_bytes,
                    command_line_bytes=max_command_line_bytes,
                    error=self.stats.last_command_error,
                )
            if isinstance(code, str):
                # UNSUPPORTED_METHOD 等错误说明 Addon 已经收到并解码了请求。
                self.stats.last_v2_error = code
            self.stats.sent_logical_messages += 1
            self.stats.max_success_logical_bytes = max(
                self.stats.max_success_logical_bytes, logical_bytes
            )
            return SendOutcome(
                True,
                frames=sent_frames,
                logical_bytes=logical_bytes,
                payload_bytes=total_payload_bytes,
                command_line_bytes=max_command_line_bytes,
            )
        finally:
            self._v2_responses.pop(logical_id, None)

    async def _send_payload(self, text: str, *, timeout: float) -> SendOutcome:
        if self._packet_mode == "scriptevent":
            return await self._send_v2_request(text, timeout=timeout)
        return await self._send_tellraw(text, timeout=timeout)

    @staticmethod
    def _probe_payload(kind: str, size: int, ws_bytes: int | None) -> str:
        """只在 JSON 对象内补空白，保持游戏收到的命令不变。"""
        if kind == "tellraw":
            build = MinecraftCommand.create_tellraw
        elif kind == "scriptevent":
            build = partial(MinecraftCommand.create_scriptevent, message_id="tester:probe")
        else:
            raise ValueError("probe 只支持 tellraw 或 scriptevent")
        overhead = len(build("").body.commandLine.encode())
        if size <= overhead:
            raise ValueError(f"{kind} 的 commandLine 至少需要 {overhead + 1} B")
        payload = build("X" * (size - overhead)).model_dump_json(exclude_none=True)
        if ws_bytes is None:
            return payload
        minimum = len(payload.encode())
        if ws_bytes < minimum:
            raise ValueError(f"WS JSON 至少需要 {minimum} B")
        return "{" + " " * (ws_bytes - minimum) + payload[1:]

    async def _cmd_probe(self, parts: list[str]) -> None:
        if len(parts) not in (4, 5):
            raise ValueError("probe <tellraw|scriptevent> <start> <end> [ws_bytes]")
        kind = parts[1]
        start, end = int(parts[2]), int(parts[3])
        ws_bytes = int(parts[4]) if len(parts) == 5 else None
        if not 1 <= start <= end <= 65_536 or (
            ws_bytes is not None and not 1 <= ws_bytes <= 1_048_576
        ):
            raise ValueError("commandLine 范围 1–65536 B，WS JSON 范围 1–1048576 B")
        # 在首包前校验区间两端，避免中途才发现固定包长放不下命令。
        self._probe_payload(kind, end, ws_bytes)
        self._probe_payload(kind, start, ws_bytes)
        await self._wait_client()
        client = self.client
        for size in range(start, end + 1):
            if client is None or self.client is not client:
                break
            payload = self._probe_payload(kind, size, ws_bytes)
            request_id = json.loads(payload)["header"]["requestId"]
            timestamp = datetime.now().isoformat()
            before = time.perf_counter()
            outcome = await self._send_command(request_id, payload, timeout=10.0)
            duration = time.perf_counter() - before
            status = "成功" if outcome.success else outcome.error or "命令失败"
            line = (
                f"probe {kind} commandLine={outcome.command_line_bytes}B "
                f"WS={outcome.payload_bytes}B {status} {duration:.3f}s"
            )
            self._log(f"{line} requestId={request_id}")
            print(line)
            record = TestRecord(
                timestamp=timestamp,
                test_type="probe",
                packet_mode=kind,
                parameters={"command": outcome.command_line_bytes, "ws": outcome.payload_bytes},
                result="success" if outcome.success else "failed",
                actual_packets=int(outcome.success),
                actual_frames=int(outcome.success),
                duration=duration,
                pps=1 / duration if outcome.success and duration else 0,
                error_msg=outcome.error,
            )
            self.test_records.append(record)
            if not outcome.success:
                break

    # ==================== 交互命令 ====================
    async def _run_console(self) -> None:
        help_text = (
            "命令:\n"
            "  wait                              等待客户端连接\n"
            "  mode [tellraw|scriptevent]        查看/切换发包模式\n"
            "  probe <tellraw|scriptevent> <start> <end> [ws_bytes]\n"
            "      原生命令逐字节测试；可固定 WS JSON 字节数。超限可能掉线。\n"
            "  burst <count> <size> [gap_ms]     连续发包\n"
            "  sweep <start> <step> <max> <size> [gap_ms]  扫描极限发包量\n"
            "  auto <start> <end> <step> [count] [gap_ms]  自动递增 payload 测试\n"
            "  stats                             查看当前统计\n"
            "  report                            生成测试报告\n"
            "  quit                              退出\n"
            "说明: scriptevent 模式中 size 是逻辑 request 的 text 长度，\n"
            f"      工具会按 {_COMMAND_BUDGET} 字节预算自动分片；--no-fragment 可关闭分片扫描单帧上限。\n"
        )
        print(help_text)
        while not self._stop.is_set():
            line = await asyncio.to_thread(input, "tester> ")
            parts = shlex.split(line)
            if not parts:
                continue
            cmd = parts[0].lower()
            try:
                if cmd == "wait":
                    await self._wait_client()
                elif cmd == "mode":
                    self._cmd_mode(parts)
                elif cmd == "probe":
                    await self._cmd_probe(parts)
                elif cmd == "burst":
                    await self._cmd_burst(parts)
                elif cmd == "sweep":
                    await self._cmd_sweep(parts)
                elif cmd == "auto":
                    await self._cmd_auto(parts)
                elif cmd == "stats":
                    self._print_stats()
                elif cmd == "report":
                    self._generate_report()
                elif cmd in {"quit", "exit"}:
                    self._log("用户请求退出")
                    self._generate_report()
                    self._stop.set()
                else:
                    print(help_text)
            except Exception as exc:
                self._log(f"命令执行错误: {exc}")
                print(f"[error] {exc}")

    async def _wait_client(self) -> None:
        if self.client:
            print("[tester] 客户端已连接")
            return
        print("[tester] 等待客户端连接...")
        await self._client_connected.wait()
        print("[tester] 已连接")

    def _cmd_mode(self, parts: list[str]) -> None:
        if len(parts) == 1:
            print(f"[mode] 当前: {self._packet_mode} (MCBEWS/2: {self._v2_state})")
            return
        mode = parts[1].lower()
        if mode not in {"tellraw", "scriptevent"}:
            raise ValueError("mode 只支持 tellraw 或 scriptevent")
        if mode == "scriptevent" and not self._negotiate_enabled:
            raise ValueError("scriptevent 模式需要启用 MCBEWS/2 协商")
        self._packet_mode = mode
        self._log(f"发包模式切换为 {mode}")
        print(f"[mode] 已切换到 {mode}")

    # ==================== Burst 测试 ====================
    async def _cmd_burst(self, parts: list[str]) -> None:
        if len(parts) < 3:
            raise ValueError("burst <count> <size> [gap_ms]")
        count = int(parts[1])
        size = int(parts[2])
        gap_ms = int(parts[3]) if len(parts) >= 4 else 0
        await self._wait_client()
        if self._packet_mode == "scriptevent":
            await self._wait_v2_ready()

        self._log(f"开始 burst 测试: count={count}, size={size}, gap_ms={gap_ms}")
        start = time.perf_counter()
        sent = 0
        frames = 0
        error_occurred = False
        last_error: str | None = None

        for i in range(count):
            if not self.client:
                error_occurred = True
                last_error = "连接断开"
                print(f"\n[burst] 在第 {i} 包时连接断开")
                break

            outcome = await self._send_payload("X" * size, timeout=1.0)
            if not outcome.success:
                error_occurred = True
                last_error = outcome.error
                print(
                    f"\n[burst] 第 {i + 1} 包失败，停止 "
                    f"(payload={self.stats.last_failed_payload_bytes}B, "
                    f"commandLine={self.stats.last_failed_command_line_bytes}B)"
                )
                break
            sent += 1
            frames += outcome.frames
            if gap_ms > 0:
                await asyncio.sleep(gap_ms / 1000)

        elapsed = time.perf_counter() - start
        pps = sent / elapsed if elapsed > 0 else 0
        result = "failed" if error_occurred else "success"

        record = TestRecord(
            timestamp=datetime.now().isoformat(),
            test_type="burst",
            packet_mode=self._packet_mode,
            parameters={"count": count, "size": size, "gap_ms": gap_ms},
            result=result,
            actual_packets=sent,
            actual_frames=frames,
            duration=elapsed,
            pps=pps,
            error_msg=last_error,
        )
        self.test_records.append(record)
        self._log(f"Burst 完成: {sent}/{count} 包, {elapsed:.2f}s, {pps:.1f} pkt/s, 结果: {result}")
        print(
            f"\n[burst] 完成: 实际发送 {sent}/{count} 包, {frames} 帧, "
            f"耗时 {elapsed:.2f}s, PPS {pps:.1f}"
        )

    # ==================== Sweep 测试 ====================
    async def _cmd_sweep(self, parts: list[str]) -> None:
        if len(parts) < 5:
            raise ValueError("sweep <start> <step> <max> <size> [gap_ms]")
        start_count = int(parts[1])
        step = int(parts[2])
        max_count = int(parts[3])
        size = int(parts[4])
        gap_ms = int(parts[5]) if len(parts) >= 6 else 0

        await self._wait_client()
        if self._packet_mode == "scriptevent":
            await self._wait_v2_ready()
        self._log(
            f"开始 sweep 测试: start={start_count}, step={step}, max={max_count}, "
            f"size={size}, gap_ms={gap_ms}"
        )
        safe = 0
        sweep_results: list[dict[str, Any]] = []

        for count in range(start_count, max_count + 1, step):
            if not self.client:
                print("[sweep] 客户端已断开，停止扫描")
                break

            print(f"[sweep] 测试 {count} 包 / payload={size}B / gap={gap_ms}ms")
            round_start = time.perf_counter()
            success = True
            sent = 0
            frames = 0
            last_error: str | None = None

            for _ in range(count):
                if not self.client:
                    success = False
                    last_error = "连接断开"
                    break
                outcome = await self._send_payload("X" * size, timeout=1.0)
                if not outcome.success:
                    success = False
                    last_error = outcome.error
                    break
                sent += 1
                frames += outcome.frames
                if gap_ms > 0:
                    await asyncio.sleep(gap_ms / 1000)

            await asyncio.sleep(1.0)
            round_elapsed = time.perf_counter() - round_start

            if success:
                safe = count
                print(
                    f"[sweep] ✅ 通过 {count} 包 (耗时 {round_elapsed:.2f}s, "
                    f"commandLine最大成功={self.stats.max_success_command_line_bytes}B)"
                )
                sweep_results.append(
                    {
                        "count": count,
                        "result": "success",
                        "actual_sent": sent,
                        "frames": frames,
                        "duration": round_elapsed,
                        "pps": sent / round_elapsed if round_elapsed > 0 else 0,
                        "max_success_payload_bytes": self.stats.max_success_payload_bytes,
                        "max_success_command_line_bytes": (
                            self.stats.max_success_command_line_bytes
                        ),
                    }
                )
            else:
                reason = "连接断开" if not self.client else f"命令错误: {last_error}"
                print(
                    f"[sweep] ❌ 在 {count} 包时触发失败 ({reason}, "
                    f"payload={self.stats.last_failed_payload_bytes}B, "
                    f"commandLine={self.stats.last_failed_command_line_bytes}B)"
                )
                sweep_results.append(
                    {
                        "count": count,
                        "result": "failed",
                        "actual_sent": sent,
                        "frames": frames,
                        "duration": round_elapsed,
                        "error": reason,
                        "failed_payload_bytes": self.stats.last_failed_payload_bytes,
                        "failed_command_line_bytes": (self.stats.last_failed_command_line_bytes),
                    }
                )
                break

        record = TestRecord(
            timestamp=datetime.now().isoformat(),
            test_type="sweep",
            packet_mode=self._packet_mode,
            parameters={
                "start": start_count,
                "step": step,
                "max": max_count,
                "size": size,
                "gap_ms": gap_ms,
            },
            result="success" if safe >= start_count else "failed",
            actual_packets=safe,
            actual_frames=sum(int(r.get("frames", 0)) for r in sweep_results),
            duration=sum(float(r.get("duration", 0)) for r in sweep_results),
            pps=0,
            error_msg=f"安全上限: {safe} 包" if safe > 0 else None,
            details=sweep_results,
        )
        self.test_records.append(record)
        self._log(f"Sweep 完成: 安全上限={safe} 包")
        print(f"\n[sweep] 当前安全上限（粗略）: {safe} 包")

    # ==================== Auto 测试 ====================
    async def _cmd_auto(self, parts: list[str]) -> None:
        if len(parts) < 4:
            raise ValueError("auto <start_size> <end_size> <step> [count] [gap_ms]")

        start_size = int(parts[1])
        end_size = int(parts[2])
        step = int(parts[3])
        count = int(parts[4]) if len(parts) >= 5 else 1
        gap_ms = int(parts[5]) if len(parts) >= 6 else 0

        if start_size < 1 or end_size < start_size or step < 1:
            raise ValueError("参数范围错误")

        await self._wait_client()
        if self._packet_mode == "scriptevent":
            await self._wait_v2_ready()
        sizes = list(range(start_size, end_size + 1, step))
        total_packets = len(sizes) * count

        self._log(
            f"开始 auto 测试: {start_size}B→{end_size}B (步长{step}B), "
            f"每大小{count}包, 间隔{gap_ms}ms, 总计{total_packets}包"
        )
        print(f"[auto] 开始递增测试: {start_size}B → {end_size}B")
        print(f"[auto] 步长: {step}B, 每级发包: {count}, 间隔: {gap_ms}ms")
        print(f"[auto] 总计 {len(sizes)} 个级别, {total_packets} 个包")
        print("-" * 60)

        start_time = time.perf_counter()
        auto_results: list[dict[str, Any]] = []
        failed_size: int | None = None
        first_failure: dict[str, Any] | None = None

        for idx, size in enumerate(sizes, 1):
            if not self.client:
                print("\n[auto] 客户端断开，终止测试")
                break

            progress = (idx / len(sizes)) * 100
            print(
                f"\r[auto] 进度: {progress:.1f}% | 测试 {size}B ({idx}/{len(sizes)})",
                end="",
                flush=True,
            )

            size_success = True
            actual_sent = 0
            frames = 0
            logical_bytes: int | None = None
            size_start = time.perf_counter()

            for seq in range(1, count + 1):
                text = self._payload_text(size, seq)
                outcome = await self._send_payload(text, timeout=1.5)
                if not outcome.success:
                    size_success = False
                    first_failure = first_failure or {
                        "size": size,
                        "sent": actual_sent,
                        "error": outcome.error or "连接断开",
                        "payload_bytes": self.stats.last_failed_payload_bytes,
                        "command_line_bytes": self.stats.last_failed_command_line_bytes,
                        "logical_bytes": self.stats.last_failed_logical_bytes,
                    }
                    break
                actual_sent += 1
                frames += outcome.frames
                logical_bytes = outcome.logical_bytes
                if gap_ms > 0 and seq < count:
                    await asyncio.sleep(gap_ms / 1000)

            size_elapsed = time.perf_counter() - size_start

            if size_success:
                auto_results.append(
                    {
                        "size": size,
                        "success": True,
                        "sent": actual_sent,
                        "frames": frames,
                        "duration": size_elapsed,
                        "pps": actual_sent / size_elapsed if size_elapsed > 0 else 0,
                        "payload_bytes": self.stats.last_payload_bytes,
                        "command_line_bytes": self.stats.last_command_line_bytes,
                        "logical_bytes": logical_bytes,
                    }
                )
                if idx % 10 == 0 or idx == len(sizes):
                    print(
                        f"\n[auto] ✅ {size}B: {actual_sent}/{count} 包, "
                        f"{size_elapsed:.2f}s, "
                        f"{actual_sent / size_elapsed if size_elapsed > 0 else 0:.1f} pkt/s, "
                        f"payload={self.stats.last_payload_bytes}B, "
                        f"commandLine={self.stats.last_command_line_bytes}B"
                    )
            else:
                failed_size = size
                auto_results.append(
                    {
                        "size": size,
                        "success": False,
                        "sent": actual_sent,
                        "frames": frames,
                        "duration": size_elapsed,
                        "error": self.stats.last_command_error or "连接断开",
                        "payload_bytes": self.stats.last_failed_payload_bytes,
                        "command_line_bytes": self.stats.last_failed_command_line_bytes,
                        "logical_bytes": self.stats.last_failed_logical_bytes,
                    }
                )
                print(f"\n[auto] ❌ {size}B: 失败 (已发送 {actual_sent}/{count} 包)")
                print(
                    f"[auto] 错误: {self.stats.last_command_error or '连接断开'} "
                    f"(payload={self.stats.last_failed_payload_bytes}B, "
                    f"commandLine={self.stats.last_failed_command_line_bytes}B)"
                )
                break  # 一旦失败立即停止递增

            if gap_ms == 0 and idx % 100 == 0:
                await asyncio.sleep(0.1)

        total_elapsed = time.perf_counter() - start_time
        print("\n" + "-" * 60)

        successful_count = sum(1 for r in auto_results if r["success"])
        failed_count = sum(1 for r in auto_results if not r["success"])
        total_sent = sum(int(r["sent"]) for r in auto_results)
        total_frames = sum(int(r["frames"]) for r in auto_results)
        max_successful_size = max((int(r["size"]) for r in auto_results if r["success"]), default=0)

        print("[auto] 测试完成:")
        print(f"  - 成功: {successful_count}/{len(sizes)} 个级别")
        print(f"  - 失败: {failed_count} 个级别")
        print(f"  - 实际发送: {total_sent}/{total_packets} 包, {total_frames} 帧")
        print(f"  - 总耗时: {total_elapsed:.2f}s")
        print(f"  - 最大成功的payload: {max_successful_size}B")
        print(f"  - 最大成功WS包: {self.stats.max_success_payload_bytes}B")
        print(f"  - 最大成功commandLine: {self.stats.max_success_command_line_bytes}B")
        if self._packet_mode == "scriptevent":
            print(f"  - 最大成功逻辑消息: {self.stats.max_success_logical_bytes}B")
        if first_failure:
            print(
                f"  - 首次失败: {first_failure['size']}B ({first_failure['error']}, "
                f"payload={first_failure['payload_bytes']}B, "
                f"commandLine={first_failure['command_line_bytes']}B)"
            )

        record = TestRecord(
            timestamp=datetime.now().isoformat(),
            test_type="auto",
            packet_mode=self._packet_mode,
            parameters={
                "start_size": start_size,
                "end_size": end_size,
                "step": step,
                "count_per_size": count,
                "gap_ms": gap_ms,
                "total_levels": len(sizes),
            },
            result=(
                "success" if not failed_size else ("partial" if successful_count > 0 else "failed")
            ),
            actual_packets=total_sent,
            actual_frames=total_frames,
            duration=total_elapsed,
            pps=total_sent / total_elapsed if total_elapsed > 0 else 0,
            error_msg=(
                f"最大成功: {max_successful_size}B, "
                f"最大成功WS包: {self.stats.max_success_payload_bytes}B, "
                f"最大成功commandLine: {self.stats.max_success_command_line_bytes}B"
            )
            + (
                f", 首次失败: {first_failure['size']}B, "
                f"失败WS包: {first_failure['payload_bytes']}B, "
                f"失败commandLine: {first_failure['command_line_bytes']}B"
                if first_failure
                else ""
            ),
            details=auto_results,
        )
        self.test_records.append(record)

        self._log(
            f"Auto 完成: 成功{successful_count}级, 失败{failed_count}级, "
            f"最大{max_successful_size}B, 发送{total_sent}包/{total_frames}帧"
        )

        if auto_results:
            self._print_auto_summary(auto_results)

    @staticmethod
    def _payload_text(size: int, seq: int) -> str:
        """构造严格长度为 size 的文本。"""
        prefix = f"LOAD_TEST:SIZE_{size}_SEQ_{seq}"
        if len(prefix) >= size:
            return prefix[:size]
        return prefix + "X" * (size - len(prefix))

    def _print_auto_summary(self, results: list[dict[str, Any]]) -> None:
        successful = [r for r in results if r["success"]]
        if len(successful) > 1:
            pps_values = [float(r.get("pps", 0)) for r in successful]
            print("\n[auto] 性能趋势:")
            print(f"  - 平均PPS: {sum(pps_values) / len(pps_values):.1f}")
            print(
                f"  - 最大PPS: {max(pps_values):.1f} "
                f"(payload={successful[pps_values.index(max(pps_values))]['size']}B)"
            )
            print(
                f"  - 最小PPS: {min(pps_values):.1f} "
                f"(payload={successful[pps_values.index(min(pps_values))]['size']}B)"
            )

    # ==================== 报告 ====================
    def _generate_report(self) -> None:
        report_file = self.log_dir / f"report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
        with open(report_file, "w", encoding="utf-8") as f:
            f.write("# MCBE WebSocket 压力测试报告\n\n")
            f.write(f"**生成时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"**会话开始**: {self.session_start.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"**服务地址**: ws://{self.host}:{self.port}\n")
            f.write(f"**常规发包模式**: {self._packet_mode}（probe 按表中命令）\n")
            v2_line = f"**MCBEWS/2**: {self._v2_state}"
            if self._v2_epoch:
                features = ",".join(sorted(self._v2_features)) or "-"
                v2_line += f" (epoch={self._v2_epoch}, features={features})"
            if self._v2_error:
                v2_line += f" — {self._v2_error}"
            f.write(v2_line + "\n\n")

            f.write("## 统计（测试次数为全程，收发数据为最近一次连接）\n\n")
            f.write(f"- 测试总次数: {len(self.test_records)}\n")
            f.write(f"- 总发包数: {self.stats.sent_packets}\n")
            f.write(f"- 总数据量: {self._format_bytes(self.stats.sent_bytes)}\n")
            f.write(
                f"- 总 commandLine 数据量: "
                f"{self._format_bytes(self.stats.sent_command_line_bytes)}\n"
            )
            f.write(f"- 最大已发送 WS payload: {self.stats.max_payload_bytes} B\n")
            f.write(f"- 最大已发送 commandLine: {self.stats.max_command_line_bytes} B\n")
            f.write(f"- 最大成功 WS payload: {self.stats.max_success_payload_bytes} B\n")
            f.write(f"- 最大成功 commandLine: {self.stats.max_success_command_line_bytes} B\n")
            if self.stats.sent_logical_messages or self.stats.sent_carrier_frames:
                f.write(f"- V2 逻辑消息: {self.stats.sent_logical_messages}\n")
                f.write(f"- V2 载体帧: {self.stats.sent_carrier_frames}\n")
                f.write(f"- 最大 V2 逻辑消息: {self.stats.max_logical_bytes} B\n")
                f.write(f"- 最大成功 V2 逻辑消息: {self.stats.max_success_logical_bytes} B\n")
            if self.stats.last_failed_command_line_bytes is not None:
                f.write(f"- 最近失败 WS payload: {self.stats.last_failed_payload_bytes} B\n")
                f.write(f"- 最近失败 commandLine: {self.stats.last_failed_command_line_bytes} B\n")
            if self.stats.last_failed_logical_bytes is not None:
                f.write(f"- 最近失败 V2 逻辑消息: {self.stats.last_failed_logical_bytes} B\n")
            f.write(
                f"- 客户端状态: "
                f"{'已断开' if self.stats.disconnected else '已连接' if self.client else '未连接'}\n"
            )
            if self.stats.disconnect_reason:
                f.write(f"- 断开原因: {self.stats.disconnect_reason}\n")
            f.write("\n")

            burst_tests = [r for r in self.test_records if r.test_type == "burst"]
            sweep_tests = [r for r in self.test_records if r.test_type == "sweep"]
            auto_tests = [r for r in self.test_records if r.test_type == "auto"]

            probes = [r for r in self.test_records if r.test_type == "probe"]
            if probes:
                f.write("## 原生命令探针（不分片，以 commandResponse 确认）\n\n")
                f.write("| 时间 | 命令 | commandLine (B) | WS JSON (B) | 耗时 | 结果 |\n")
                f.write("|---|---|---:|---:|---:|---|\n")
                for probe in probes:
                    status = "成功" if probe.result == "success" else probe.error_msg or "失败"
                    f.write(
                        f"| {probe.timestamp[11:19]} | {probe.packet_mode} | "
                        f"{probe.parameters['command']} | {probe.parameters['ws']} | "
                        f"{probe.duration:.3f}s | {status} |\n"
                    )
                f.write("\n")

            if burst_tests:
                f.write("## Burst 测试结果\n\n")
                f.write(
                    "| # | 时间 | 模式 | 目标包数 | Payload | 间隔 | 实际发包 | 帧数 | "
                    "耗时 | PPS | 结果 |\n"
                )
                f.write(
                    "|---|------|------|---------|---------|------|---------|------|"
                    "------|-----|------|\n"
                )
                for i, test in enumerate(burst_tests, 1):
                    params = test.parameters
                    f.write(
                        f"| {i} | {test.timestamp[11:19]} | {test.packet_mode} | "
                        f"{params['count']} | {self._format_bytes(params['size'])} | "
                        f"{params['gap_ms']}ms | {test.actual_packets} | "
                        f"{test.actual_frames} | {test.duration:.2f}s | "
                        f"{test.pps:.1f} | {'✅' if test.result == 'success' else '❌'} |\n"
                    )
                f.write("\n")

            if sweep_tests:
                f.write("## Sweep 测试结果\n\n")
                for i, test in enumerate(sweep_tests, 1):
                    params = test.parameters
                    f.write(f"### Sweep #{i}: Payload {self._format_bytes(params['size'])}\n\n")
                    f.write(
                        f"- 模式: {test.packet_mode}\n"
                        f"- 扫描范围: {params['start']} → {params['max']} "
                        f"(步长 {params['step']})\n"
                        f"- 发包间隔: {params['gap_ms']}ms\n"
                        f"- **安全上限: {test.actual_packets} 包**\n"
                    )
                    if test.details:
                        f.write("\n详细数据:\n")
                        f.write(
                            "| 包数 | 结果 | 实际发送 | 帧数 | 耗时 | PPS | "
                            "最大成功WS包 | 最大成功commandLine | 失败WS包 | "
                            "失败commandLine |\n"
                        )
                        f.write(
                            "|------|------|----------|------|------|-----|"
                            "-------------|-------------------|----------|"
                            "----------------|\n"
                        )
                        for r in test.details:
                            f.write(
                                f"| {r['count']} | {r['result']} | "
                                f"{r['actual_sent']} | {r.get('frames', 0)} | "
                                f"{r['duration']:.2f}s | {r.get('pps', 0):.1f} | "
                                f"{r.get('max_success_payload_bytes', '')} | "
                                f"{r.get('max_success_command_line_bytes', '')} | "
                                f"{r.get('failed_payload_bytes', '')} | "
                                f"{r.get('failed_command_line_bytes', '')} |\n"
                            )
                    f.write("\n")

            if auto_tests:
                f.write("## 自动递增测试结果\n\n")
                for i, test in enumerate(auto_tests, 1):
                    params = test.parameters
                    f.write(
                        f"### Auto #{i}: {self._format_bytes(params['start_size'])} → "
                        f"{self._format_bytes(params['end_size'])}\n\n"
                    )
                    f.write(
                        f"- 模式: {test.packet_mode}\n"
                        f"- 步长: {self._format_bytes(params['step'])}\n"
                        f"- 每级发包: {params['count_per_size']} 包\n"
                        f"- 发包间隔: {params['gap_ms']}ms\n"
                        f"- 测试级别: {params['total_levels']}\n"
                        f"- 实际发送: {test.actual_packets} 包 / "
                        f"{test.actual_frames} 帧\n"
                        f"- 总耗时: {test.duration:.2f}s\n"
                        f"- **最大成功Payload: {test.error_msg}**\n"
                    )
                    if test.details:
                        f.write("\n详细数据 (前20和后20条):\n")
                        f.write(
                            "| Payload | 结果 | 发送 | 帧数 | 耗时 | PPS | "
                            "WS包字节 | commandLine字节 | 逻辑字节 |\n"
                        )
                        f.write(
                            "|---------|------|------|------|------|-----|"
                            "----------|-----------------|----------|\n"
                        )
                        details_to_show = (
                            test.details[:20] + test.details[-20:]
                            if len(test.details) > 40
                            else test.details
                        )
                        if len(test.details) > 40:
                            f.write("| ... | ... | ... | ... | ... | ... | ... | ... | ... |\n")
                        for d in details_to_show:
                            icon = "✅" if d["success"] else "❌"
                            f.write(
                                f"| {self._format_bytes(d['size'])} | {icon} | "
                                f"{d['sent']} | {d.get('frames', 0)} | "
                                f"{d['duration']:.3f}s | {d.get('pps', 0):.1f} | "
                                f"{d.get('payload_bytes', '')} | "
                                f"{d.get('command_line_bytes', '')} | "
                                f"{d.get('logical_bytes', '') or ''} |\n"
                            )
                    f.write("\n")

            f.write("## 性能汇总\n\n")
            if auto_tests:
                for test in auto_tests:
                    if test.details:
                        successful = [r for r in test.details if r["success"]]
                        if successful:
                            max_pps = max(successful, key=lambda x: x.get("pps", 0))
                            f.write(
                                f"- **最大PPS**: {max_pps.get('pps', 0):.1f} pkt/s "
                                f"(payload: {self._format_bytes(max_pps['size'])})\n"
                            )
                            f.write(
                                f"- **最大Payload**: "
                                f"{self._format_bytes(max(r['size'] for r in successful))}\n"
                            )
            if burst_tests:
                successful_bursts = [t for t in burst_tests if t.result == "success"]
                if successful_bursts:
                    f.write(
                        f"- **峰值吞吐量**: {max(t.pps for t in successful_bursts):.1f} pkt/s\n"
                    )

        self._log(f"报告已生成: {report_file}")
        print(f"\n[report] 报告已生成: {report_file}")
        print(f"[report] 日志文件: {self.log_file}")
        self._print_summary()

    def _print_summary(self) -> None:
        print("\n" + "=" * 50)
        print("测试摘要")
        print("=" * 50)
        print(f"测试次数: {len(self.test_records)}")
        print(
            f"总发包: {self.stats.sent_packets} / "
            f"总数据: {self._format_bytes(self.stats.sent_bytes)}"
        )
        if self._packet_mode == "scriptevent":
            print(
                f"V2 逻辑消息: {self.stats.sent_logical_messages} / "
                f"载体帧: {self.stats.sent_carrier_frames}"
            )
        auto_tests = [t for t in self.test_records if t.test_type == "auto"]
        if auto_tests:
            for t in auto_tests:
                print(
                    f"Auto [{self._format_bytes(t.parameters['start_size'])}→"
                    f"{self._format_bytes(t.parameters['end_size'])}]: {t.error_msg}"
                )
        print(f"报告文件: {self.log_dir}")
        print("=" * 50 + "\n")

    def _print_stats(self) -> None:
        print(
            f"[stats] sent_packets={self.stats.sent_packets}, "
            f"sent_bytes={self.stats.sent_bytes}, "
            f"command_line_bytes={self.stats.sent_command_line_bytes}, "
            f"max_payload_bytes={self.stats.max_payload_bytes}, "
            f"max_command_line_bytes={self.stats.max_command_line_bytes}, "
            f"max_success_payload_bytes={self.stats.max_success_payload_bytes}, "
            f"max_success_command_line_bytes={self.stats.max_success_command_line_bytes}, "
            f"last_failed_payload_bytes={self.stats.last_failed_payload_bytes}, "
            f"last_failed_command_line_bytes={self.stats.last_failed_command_line_bytes}, "
            f"connected={self.client is not None}, "
            f"disconnected={self.stats.disconnected}, "
            f"reason={self.stats.disconnect_reason}, "
            f"last_cmd_error={self.stats.last_command_error}"
        )
        print(
            f"[stats] mode={self._packet_mode}, v2={self._v2_state}, "
            f"epoch={self._v2_epoch}, "
            f"v2_logical={self.stats.sent_logical_messages}, "
            f"v2_frames={self.stats.sent_carrier_frames}, "
            f"v2_max_logical={self.stats.max_logical_bytes}, "
            f"v2_max_success_logical={self.stats.max_success_logical_bytes}, "
            f"v2_last_error={self.stats.last_v2_error}"
        )
        print(f"[stats] 已记录 {len(self.test_records)} 次测试")


def main() -> None:
    parser = argparse.ArgumentParser(description="MCBE WebSocket 压测工具（MCBEWS/2 适配版）")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--log-dir", default="test_logs", help="日志和报告存储目录")
    parser.add_argument(
        "--packet",
        choices=("tellraw", "scriptevent"),
        default="tellraw",
        help="发包模式：tellraw（原生命令）或 scriptevent（MCBEWS/2 载体帧）",
    )
    parser.add_argument(
        "--no-negotiate",
        action="store_true",
        help="不进行 MCBEWS/2 协商（仅 tellraw 模式）",
    )
    parser.add_argument(
        "--no-fragment",
        action="store_true",
        help=f"scriptevent 模式不按 {_COMMAND_BUDGET} 字节分片，用于扫描单帧上限",
    )
    parser.add_argument(
        "--negotiation-timeout",
        type=float,
        default=5.0,
        help="MCBEWS/2 协商超时秒数",
    )
    args = parser.parse_args()
    if args.packet == "scriptevent" and args.no_negotiate:
        parser.error("--packet scriptevent 需要 MCBEWS/2 协商，不能与 --no-negotiate 同时使用")

    tester = InteractiveWSTester(
        args.host,
        args.port,
        args.log_dir,
        packet_mode=args.packet,
        negotiate=not args.no_negotiate,
        no_fragment=args.no_fragment,
        negotiation_timeout=args.negotiation_timeout,
    )
    with suppress(KeyboardInterrupt):
        asyncio.run(tester.start())


if __name__ == "__main__":
    main()
