"""chat 实录的只读来源投影。位置均为原始数组下标，隐藏项仍占位。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from tools.audit.store import parse_json

Row = dict[str, Any]

_LABELS = {
    "reminder": ("系统提醒", "SystemReminders", "指令"),
    "budget": ("预算提醒", "RunBudget", "指令"),
    "combined": ("系统提醒、预算提醒", "SystemReminders / RunBudget", "指令"),
    "script_fault": ("运行时反馈", "ScriptFaultPart · eval_registry", "数据"),
    "generated_reminder": ("生成式提醒", "GeneratedReminderPart", "数据"),
    "instruction": ("其他注入", "InstructionCapabilityPart", "指令"),
    "data": ("其他注入", "CapabilityPart", "数据"),
    "system": ("其他注入", "system", "指令"),
    "system_reminder": ("系统提醒", "system", "指令"),
    "delta": ("指令更新", "InstructionDeltaPart", "指令"),
    "environment": ("环境信息", "RepoContext", "数据"),
}
_SEMANTICS = {"summary": "压缩摘要", "retry": "重试提示", "note": "框架说明"}
_SCOPES = {"request": "本次请求", "conversation": "会话"}


def _texts(messages: list[Any]) -> list[Row]:
    return [
        {"message": i, "part": j, "role": message["role"], "value": part}
        for i, message in enumerate(messages)
        if isinstance(message, dict)
        and message.get("role") in ("user", "system")
        and isinstance(message.get("parts"), list)
        for j, part in enumerate(message["parts"])
        if isinstance(part, dict) and part.get("type") == "text" and not part.get("kind")
    ]


@dataclass
class TurnEvidence:
    root: list[Any] = field(default_factory=list)
    index: int | None = None
    events: list[Row] = field(default_factory=list)
    auxiliary: bool = False
    preview: str | None = None
    failed: bool = False

    def payloads(self, event_type: str) -> list[Row]:
        return [
            event["payload"]
            for event in self.events
            if isinstance(event, dict)
            and event.get("type") == event_type
            and isinstance(event.get("payload"), dict)
        ]


@dataclass
class Projection:
    turn_start: int | None = None
    injections: list[Row] = field(default_factory=list)
    semantics: list[Row] = field(default_factory=list)
    fresh: list[tuple[Row, str]] = field(default_factory=list)

    def excluded_positions(self) -> set[tuple[int, int]]:
        result = {(r["message"], r["part"]) for r in self.semantics}
        for item in self.injections:
            end = item.get("end_part") or item["part"]
            result.update((item["message"], j) for j in range(item["part"], end + 1))
        return result

    def add(self, group: list[Row], kind: str, fresh: bool, scope: str = "") -> None:
        if not group:
            return
        if any(
            row["value"].get("visible") is False or not isinstance(row["value"].get("content"), str)
            for row in group
        ):
            return
        if kind in _SEMANTICS:
            self.semantics.extend(
                {"message": r["message"], "part": r["part"], "semantic": _SEMANTICS[kind]}
                for r in group
            )
            return
        if kind not in _LABELS:
            return
        # 支持独立 system 通道的模型会把数据说明拆成另一条消息；定位到数据本身。
        first = group[0]
        last = group[-1]
        if first["message"] != last["message"]:
            if len(group) < 2 or group[1]["message"] != last["message"]:
                return
            self.add(group[:1], "note", False)
            first = group[1]
            group = group[1:]
        if last["part"] - first["part"] + 1 != len(group):
            return
        label, source, nature = _LABELS[kind]
        item = {
            "message": first["message"],
            "part": first["part"],
            "label": label,
            "source": source,
            "nature": nature,
        }
        if scope in _SCOPES:
            item["scope"] = _SCOPES[scope]
        if len(group) > 1:
            item["end_part"] = last["part"]
        self.injections.append(item)
        if fresh:
            # 正文展示不重复说明和框架标签；上下文及实录保留全部原片段。
            body = group[-2] if nature == "数据" and len(group) >= 3 else first
            self.fresh.append((item, body["value"]["content"]))


def _typed(texts: list[Row], marks: Any, tail: int) -> Projection:
    result = Projection()
    if not isinstance(marks, dict) or marks.get("count") != len(texts):
        return result
    turn = marks.get("turn")
    if type(turn) is int and 0 <= turn < len(texts):
        result.turn_start = texts[turn]["message"]
    items = marks.get("items")
    if not isinstance(items, list):
        return result
    previous = -1
    for item in items:
        if not isinstance(item, dict):
            continue
        start, end = item.get("first"), item.get("last")
        if (
            type(start) is not int
            or type(end) is not int
            or not previous < start <= end < len(texts)
        ):
            return Projection()
        previous = end
        fresh = item.get("current") is True and texts[start]["message"] >= tail
        result.add(texts[start : end + 1], str(item.get("kind")), fresh, str(item.get("scope")))
    return result


def _delivered(content: str, feedback: list[Row]) -> bool:
    # 旧脚本回执不含 feedback_id。只认当前消费轮已交付且执行、实例标识唯一的诊断。
    if not content:
        return False
    for line in content.splitlines():
        data = parse_json(line)
        if not isinstance(data, dict):
            return False
        matches = [
            event
            for event in feedback
            if event.get("status") == "delivered"
            and all(
                data.get(key) and data[key] == event.get(key)
                for key in ("execution_id", "instance_id")
            )
        ]
        if len(matches) != 1:
            return False
    return True


def reminder_block(text: str) -> bool:
    return any(
        text.startswith(f"<{tag}>") and text.endswith(f"</{tag}>")
        for tag in ("system-reminder", "system_remind")
    )


def _legacy_reminder(
    text: str,
    previous: str,
    systems: list[str],
    players: list[str],
    evidence: TurnEvidence,
) -> bool:
    # 独立玩家输入 → 同一消息的包装。玩家直接引用的标签、自行补充的同文均不能证明来源。
    if not text.startswith("<system>") or not text.endswith("</system>"):
        return False
    body = text.removeprefix("<system>").removesuffix("</system>")
    if not reminder_block(body) or not isinstance(previous, str) or not previous:
        return False
    steers = evidence.payloads("step.steered")
    if any(
        p.get("text") == text or (not p.get("text") and p.get("text_chars") == len(text))
        for p in steers
    ):
        return False
    if previous not in players and previous != evidence.preview:
        return False
    # 失败根记录可能保存了适配后的包装。旧版也为非玩家入队写空事件，
    # 只有明确的零字空串才能排除，缺失正文仍可能是玩家补充。
    failed_copy = (
        evidence.failed
        and bool(steers)
        and all(
            isinstance(p.get("text"), str)
            and (p["text"] or (type(p.get("text_chars")) is int and p["text_chars"] == 0))
            for p in steers
        )
        and players[:1] == [previous]
        and players.count(text) <= 1
        and evidence.preview in [text, *(p["text"] for p in steers if p["text"])]
    )
    if text in players and not failed_copy:
        return False
    for event in evidence.payloads("step.reminder"):
        preview = event.get("preview")
        if (
            event.get("injected") is not True
            or event.get("chars") != len(body)
            or not isinstance(preview, str)
            or not preview
            or not body.startswith(preview)
        ):
            continue
        if body in systems or (
            (previous == evidence.preview or failed_copy) and len(preview) == min(200, len(body))
        ):
            return True
    return False


def _legacy(texts: list[Row], messages: list[Any], tail: int, evidence: TurnEvidence) -> Projection:
    result = Projection()
    index = evidence.index
    root = evidence.root
    if (
        index is not None
        and 0 <= index < min(len(root), len(messages))
        and root[:index] == messages[:index]
        and isinstance(messages[index], dict)
        and messages[index].get("role") != "assistant"
    ):
        result.turn_start = index
        tail = max(tail, index)
    root_texts = _texts(root[index or 0 :])
    systems = [
        r["value"]["content"]
        for r in root_texts
        if r["role"] == "system" and isinstance(r["value"].get("content"), str)
    ]
    players = [
        r["value"]["content"]
        for r in root_texts
        if r["role"] == "user" and isinstance(r["value"].get("content"), str)
    ]
    feedback = evidence.payloads("step.script_feedback")
    opening = '<pyai:data kind="mcbe.script_fault">'
    contents = [row["value"].get("content") for row in texts]
    # 历史回放或请求开头的常驻 system 消息不算本次新增；旧版工具返回也在 user 通道。
    first_input = next(
        (
            i
            for i, m in enumerate(messages)
            if i >= tail and isinstance(m, dict) and m.get("role") in ("user", "tool")
        ),
        len(messages),
    )
    for i, row in enumerate(texts):
        text = contents[i]
        if not isinstance(text, str) or not text or row["message"] < tail:
            continue
        if (
            feedback
            and opening in text
            and "eval_registry" in text
            and i + 3 < len(texts)
            and contents[i + 1] == opening
            and contents[i + 3] == "</pyai:data>"
            and isinstance(contents[i + 2], str)
            and _delivered(contents[i + 2], feedback)
            and contents.count(contents[i + 2]) == 1
        ):
            result.add(texts[i : i + 4], "script_fault", True, "request")
        elif row["role"] == "system" and row["message"] > first_input:
            # system 是可信通道，并非所有消息都由提醒能力产生。早期导出会连写同一记录。
            kind = "system_reminder" if reminder_block(text) else "system"
            repeated = (
                i > 0
                and texts[i - 1]["role"] == "system"
                and contents[i - 1] == text
                and texts[i - 1]["message"] > first_input
                and texts[i - 1]["value"].get("visible") is not False
            )
            result.add([row], kind, not repeated)
        elif (
            row["role"] == "user"
            and row["part"] > 0
            and i > 0
            and texts[i - 1]["message"] == row["message"]
            and texts[i - 1]["part"] == row["part"] - 1
            and texts[i - 1]["value"].get("visible") is not False
            and _legacy_reminder(text, contents[i - 1], systems, players, evidence)
            and contents.count(text) == 1
        ):
            result.add([row], "reminder", True, "request")
    return result


def project(span: Row, messages: list[Any], evidence: TurnEvidence) -> Projection:
    """重放的片段保留输入标注，只有末次响应之后的新增片段可产生轨迹行。"""
    if evidence.auxiliary or not messages:
        return Projection()
    tail = max(
        (
            i + 1
            for i, message in enumerate(messages)
            if isinstance(message, dict) and message.get("role") == "assistant"
        ),
        default=0,
    )
    texts = _texts(messages)
    for event in span.get("events") or []:
        if isinstance(event, dict) and event.get("name") == "mcbe.context":
            attrs = event.get("attributes") or {}
            if not isinstance(attrs, dict):
                return Projection()
            return _typed(texts, parse_json(attrs.get("positions")), tail)
    return _legacy(texts, messages, tail, evidence)
