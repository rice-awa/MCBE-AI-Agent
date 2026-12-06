"""Host 命令策略的纯函数测试。"""

from __future__ import annotations

from services.agent.command_policy import command_entrypoints, find_denied_command


def test_entrypoints_plain_command() -> None:
    assert command_entrypoints("say hello") == ["say"]


def test_entrypoints_ignores_leading_slash() -> None:
    assert command_entrypoints("/time set day") == ["time"]


def test_entrypoints_splits_compound_commands() -> None:
    assert command_entrypoints("say a; time set day\ntp @s 0 0 0") == [
        "say",
        "time",
        "tp",
    ]


def test_entrypoints_sees_through_execute_run() -> None:
    assert command_entrypoints("execute as @a run setblock ~ ~ ~ stone") == [
        "execute",
        "setblock",
    ]


def test_empty_command_has_no_entrypoints() -> None:
    assert command_entrypoints("   ") == []
    assert command_entrypoints("/") == []


def test_entrypoints_normalize_slashes_per_segment_and_after_run() -> None:
    assert command_entrypoints("say hi; /stop") == ["say", "stop"]
    assert command_entrypoints("/execute as @a run /setblock ~ ~ ~ stone") == [
        "execute",
        "setblock",
    ]


def test_denylist_is_case_insensitive_and_normalized() -> None:
    denied = ["/OP", " SetBlock ", ""]
    assert find_denied_command("/op Alex", denied) == "op"
    assert find_denied_command("execute as @a run SETBLOCK ~ ~ ~ stone", denied) == "setblock"
    assert find_denied_command("say hi", denied) is None


def test_empty_denylist_allows_everything() -> None:
    assert find_denied_command("stop", []) is None
