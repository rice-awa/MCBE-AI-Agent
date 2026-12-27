"""动态 JS 准入规则：与 Addon 共用同一份夹具和规则文件。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from services.agent.dynamic_js.guards import (
    GuardRulesError,
    check_code,
    check_subscription,
    check_subscription_signal,
    load_guard_rules,
)

ROOT = Path(__file__).resolve().parents[1]
RULES_FILE = (
    ROOT
    / "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
)
FIXTURE = ROOT / "tests/fixtures/dynamic_js_guards.json"


@pytest.fixture(scope="module")
def rules():
    return load_guard_rules(RULES_FILE)


@pytest.fixture(scope="module")
def fixture() -> dict[str, list[str]]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_shared_fixture_is_present_and_shaped(fixture: dict[str, list[str]]) -> None:
    assert fixture["allowed"]
    assert fixture["rejected"]


@pytest.mark.parametrize("code", json.loads(FIXTURE.read_text(encoding="utf-8"))["allowed"])
def test_allowed_fixture_is_accepted(code: str, rules) -> None:
    assert check_code(code, rules) is None


@pytest.mark.parametrize(
    "code", json.loads(FIXTURE.read_text(encoding="utf-8"))["rejected"]
)
def test_rejected_fixture_is_refused(code: str, rules) -> None:
    violation = check_code(code, rules)
    assert violation is not None
    assert violation.reason == "GUARD_REJECTED"
    assert violation.detail


def test_while_and_do_are_statement_only(rules) -> None:
    assert check_code("const o = { while: 1, do: 2 };", rules) is None
    assert check_code("return o.while + o.do;", rules) is None
    assert check_code("while (x) {}", rules) is not None
    assert check_code("do {} while (x);", rules) is not None


def test_iterable_and_bounded_loops_are_allowed(rules) -> None:
    assert check_code("for (const x of xs) {}", rules) is None
    assert check_code("for (const k in obj) {}", rules) is None
    assert check_code("for (const [k, v] of entries) {}", rules) is None
    assert check_code("for (;;) {}", rules) is not None
    assert check_code("for (let i = 0; i < 3; i++) {}", rules) is None


def test_template_substitutions_are_inspected(rules) -> None:
    assert check_code("const t = `literal eval(1)`;", rules) is None
    assert check_code("const t = `${ { do: 1 }.do }`;", rules) is None
    assert check_code("const t = `${eval('1')}`;", rules) is not None


def test_regex_literals_do_not_hide_statements(rules) -> None:
    assert check_code("const r = /while|do|eval/gi;", rules) is None
    assert check_code("const r = /x/; while (true) {}", rules) is not None


def test_banned_identifier_is_rejected_in_any_position(rules) -> None:
    assert check_code("player.runCommand('say hi')", rules) is not None
    assert check_code("obj.require('fs')", rules) is not None
    assert check_code("import('x')", rules) is not None


def test_missing_or_invalid_rule_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(GuardRulesError, match="not found"):
        load_guard_rules(tmp_path / "missing.json")

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(GuardRulesError, match="valid JSON"):
        load_guard_rules(broken)

    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({"banned_keywords": []}), encoding="utf-8")
    with pytest.raises(GuardRulesError, match="banned_identifiers"):
        load_guard_rules(wrong)


def test_subscription_signal_namespace() -> None:
    assert check_subscription_signal("world.afterEvents.itemUse") is None
    assert check_subscription_signal("system.afterEvents.scriptEventReceive") is None
    assert check_subscription_signal("world.beforeEvents.playerBreakBlock") is None
    assert check_subscription_signal("world.beforeEvents.itemUse") is None
    assert check_subscription_signal("world.beforeEvents.playerInteractWithBlock") is None
    system_before = check_subscription_signal("system.beforeEvents.startup")
    assert system_before is not None
    assert system_before.reason == "BEFORE_EVENTS_UNSUPPORTED"
    assert "world.beforeEvents" in system_before.detail
    for signal in (
        "world.afterEvents",
        "world.beforeEvents",
        "world.beforeEvents.",
        "world.beforeEvents.item-use",
        "world.beforeEvents.1bad",
        "dimension.afterEvents.foo",
        "dimension.beforeEvents.foo",
        "world.events.itemUse",
    ):
        violation = check_subscription_signal(signal)
        assert violation is not None, signal
        assert violation.reason == "UNKNOWN_SIGNAL", signal
        assert "world.beforeEvents" in violation.detail


def test_check_subscription_combines_signal_and_handler(rules) -> None:
    assert (
        check_subscription("world.afterEvents.itemUse", "ctx.log('ok')", rules)
        is None
    )
    assert (
        check_subscription(
            "world.beforeEvents.playerBreakBlock", "ctx.log('ok')", rules
        )
        is None
    )
    assert (
        check_subscription(
            "system.beforeEvents.startup", "ctx.log('ok')", rules
        ).reason
        == "BEFORE_EVENTS_UNSUPPORTED"
    )
    assert (
        check_subscription(
            "world.beforeEvents.unknownEvent", "ctx.log('ok')", rules
        )
        is None
    )
    assert check_subscription(
        "world.afterEvents.itemUse", "while (true) {}", rules
    ) is not None
    assert check_subscription(
        "world.beforeEvents.playerBreakBlock", "while (true) {}", rules
    ) is not None


def test_counted_loop_switch_does_not_disable_other_rules(rules):
    from dataclasses import replace

    disabled = replace(rules, c_style_for=False)
    assert check_code('for (;;) {}', disabled) is None
    assert check_code('for (;;) {while(true){}}', disabled) is not None
    assert 'ctx.batch' in check_code('for(let i=0;i<257;i++){}', rules).detail


def test_unknown_callback_points_to_the_loop_not_the_comment(rules) -> None:
    code = 'xs.map(() => { // for\r\n/*🙂*/ for(let i=0;i<2;i++){} });'
    violation = check_code(code, rules)
    assert violation is not None
    assert (violation.line, violation.column) == (2, 8)
    assert violation.detail.startswith("for 边界不明：外层迭代或回调次数未知")


@pytest.mark.parametrize("code", ["while(true){}", "eval('')", r"\u0065val('')"])
def test_forbidden_token_position_does_not_change_rule_identity(code, rules) -> None:
    violation = check_code("// generated\n  " + code, rules)
    assert violation is not None
    assert (violation.line, violation.column) == (2, 3)
    assert violation == check_code(code, rules)
