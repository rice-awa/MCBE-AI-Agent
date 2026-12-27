"""Dynamic JS admission guards.

Host and Addon read the same rule file
(``MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json``) so
the two sides cannot drift independently.  The checks run on a small token
stream after string, template, comment and regex literals are skipped; a plain
regular expression over the source would reject harmless text such as
``"while (true)"`` or a comment.

``while`` / ``do`` are rejected only in statement position: a property access
(``obj.while``) and an object-literal key (``{ do: 1 }``) are allowed, where a
key means the keyword is immediately followed by ``:`` and preceded by ``{`` or
``,``.  Counted loops are checked separately against a static budget.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .loops import loop_error

WORLD_DEPLOYMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")

_OPERATOR = re.compile(r">>>=|<<=|>>=|\*\*=|&&=|\|\|=|\?\?=|===?|!==?|=>|\+\+|--|[<>+*/%&|^-]=")
_GUARD_REJECTED = "GUARD_REJECTED"
_BEFORE_EVENTS_UNSUPPORTED = "BEFORE_EVENTS_UNSUPPORTED"
_UNKNOWN_SIGNAL = "UNKNOWN_SIGNAL"

#: Maximum template/brace nesting the tokenizer follows before treating the
#: remaining literal as plain text.  Bounds recursion on hostile input.
_MAX_TEMPLATE_DEPTH = 64

_IDENT_RE = re.compile(r"(?:[A-Za-z_$]|[^\x00-\x7f\s\ufeff])(?:[A-Za-z_$0-9]|[^\x00-\x7f\s\ufeff])*")
_NUMBER_RE = re.compile(
    r"(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)"
)

# ``/`` starts a regex literal after any punctuator except a closing bracket,
# matching the Addon tokenizer.  A plain whitelist diverges on inputs such as
# ``value / /while/.test(text)`` where the second slash opens a regex.
_REGEX_PREV_FORBIDDEN_PUNCT = frozenset({")", "]", "}", "++", "--"})
_REGEX_PREV_KEYWORDS = frozenset(
    {
        "await",
        "of",
        "yield",
        "case",
        "delete",
        "do",
        "else",
        "in",
        "instanceof",
        "new",
        "return",
        "throw",
        "typeof",
        "void",
    }
)

_SIGNAL_MEMBER_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_SIGNAL_ROOTS = {"world": frozenset({"beforeEvents", "afterEvents"}), "system": frozenset({"afterEvents"})}


class GuardRulesError(ValueError):
    """The shared rule file is missing, unreadable or malformed."""


@dataclass(frozen=True, slots=True)
class GuardRules:
    """Parsed admission rules from the shared JSON file."""

    banned_keywords: frozenset[str]
    banned_identifiers: frozenset[str]
    c_style_for: bool = True

    def __post_init__(self) -> None:
        # 直接构造时也切断外部可变集合；工作区与网关按规则内容复用准入。
        object.__setattr__(self, "banned_keywords", frozenset(self.banned_keywords))
        object.__setattr__(self, "banned_identifiers", frozenset(self.banned_identifiers))


@dataclass(frozen=True, slots=True)
class GuardViolation:
    """A rejected code sample: stable reason plus a short detail."""

    reason: str
    detail: str
    # 同一规则在打包代码和源文件中的位置不同。
    line: int | None = field(default=None, compare=False)
    column: int | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    value: str
    start: int | None = None


def load_guard_rules(path: Path | str) -> GuardRules:
    """Load the shared rule file; raise :class:`GuardRulesError` on failure."""

    rules_path = Path(path)
    try:
        raw = json.loads(rules_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise GuardRulesError(f"guard rules file not found: {rules_path}") from exc
    except OSError as exc:
        raise GuardRulesError(f"guard rules file cannot be read: {rules_path}: {exc}") from exc
    except ValueError as exc:
        raise GuardRulesError(f"guard rules file is not valid JSON: {rules_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise GuardRulesError(f"guard rules root must be an object: {rules_path}")

    keywords = _rule_list(raw, "banned_keywords", rules_path)
    identifiers = _rule_list(raw, "banned_identifiers", rules_path)
    c_style_for = raw.get("c_style_for", True)
    if not isinstance(c_style_for, bool):
        raise GuardRulesError(
            f"guard rules field 'c_style_for' must be a boolean: {rules_path}"
        )
    return GuardRules(
        banned_keywords=frozenset(keywords),
        banned_identifiers=frozenset(identifiers),
        c_style_for=c_style_for,
    )


def _rule_list(raw: dict[str, object], key: str, path: Path) -> list[str]:
    value = raw.get(key)
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise GuardRulesError(
            f"guard rules field {key!r} must be a list of non-empty strings: {path}"
        )
    return [item.strip() for item in value]


def _rejected(code: str, start: int | None, detail: str) -> GuardViolation:
    if start is None:
        return GuardViolation(_GUARD_REJECTED, detail)
    lines = re.split(r"\r\n?|[\n\u2028\u2029]", code[:start])
    # 与 JS 和 TypeScript 的列号一致，按 UTF-16 代码单元计数。
    column = len(lines[-1].encode("utf-16-le", "surrogatepass")) // 2 + 1
    return GuardViolation(_GUARD_REJECTED, detail, len(lines), column)


def check_code(code: str, rules: GuardRules) -> GuardViolation | None:
    """Return the first admission violation in ``code``, or ``None``."""

    tokens = tokenize(code)

    for token in tokens:
        # A backslash outside string / template / regex literals can only be an
        # identifier escape (a Unicode-escaped spelling of eval), so reject it
        # instead of trying to decode every banned name.
        if token.kind == "punct" and token.value == "\\":
            return _rejected(code, token.start, "禁止使用转义序列拼写标识符")
        if token.kind == "ident" and token.value in rules.banned_identifiers:
            return _rejected(code, token.start, f"禁止的标识符：{token.value}")

    for index, token in enumerate(tokens):
        if token.kind != "ident":
            continue
        if token.value not in rules.banned_keywords:
            continue
        if _is_member_or_key(tokens, index):
            continue
        return _rejected(code, token.start, f"禁止的关键字：{token.value}")

    if rules.c_style_for and (error := loop_error([t.value for t in tokens], code)):
        position, detail = error
        return _rejected(code, tokens[position].start if position is not None else None, detail)
    return None


def check_subscription_signal(signal: str) -> GuardViolation | None:
    """Validate the subscription signal shape and namespace.

    Only three-segment ``world.beforeEvents.*``, ``world.afterEvents.*`` and
    ``system.afterEvents.*`` paths are admitted.  The Addon verifies whether
    the event member exists in the target version; the Host rejects malformed
    paths, system before events and unknown namespaces before anything leaves
    the process.
    """

    value = signal.strip()
    parts = value.split(".")
    if len(parts) != 3 or not _SIGNAL_MEMBER_RE.fullmatch(parts[2]):
        return GuardViolation(
            reason=_UNKNOWN_SIGNAL,
            detail=(
                "订阅信号只支持 world.beforeEvents.*、world.afterEvents.* "
                "或 system.afterEvents.*"
            ),
        )
    root, family, _member = parts
    if root == "system" and family == "beforeEvents":
        return GuardViolation(
            reason=_BEFORE_EVENTS_UNSUPPORTED,
            detail=(
                "不支持 system.beforeEvents 订阅；请使用 world.beforeEvents.* "
                "或 afterEvents"
            ),
        )
    if family in _SIGNAL_ROOTS.get(root, frozenset()):
        return None
    return GuardViolation(
        reason=_UNKNOWN_SIGNAL,
        detail=(
            "订阅信号只支持 world.beforeEvents.*、world.afterEvents.* "
            "或 system.afterEvents.*"
        ),
    )


def check_subscription(
    signal: str, code: str, rules: GuardRules
) -> GuardViolation | None:
    """Validate a subscription's signal and handler body together."""

    signal_violation = check_subscription_signal(signal)
    if signal_violation is not None:
        return signal_violation
    return check_code(code, rules)


def tokenize(code: str) -> tuple[_Token, ...]:
    """Tokenize ``code`` into identifiers, numbers and punctuators."""

    tokens, _ = _scan(code, 0, stop_on_brace=False, depth=0)
    return tuple(tokens)


def _scan(
    code: str,
    start: int,
    *,
    stop_on_brace: bool,
    depth: int,
) -> tuple[list[_Token], int]:
    tokens: list[_Token] = []
    index = start
    brace_depth = 0
    control_parens: list[bool] = []
    after_control = False
    length = len(code)

    while index < length:
        char = code[index]

        if char.isspace() or char == "\ufeff":
            index += 1
            continue

        if stop_on_brace and char == "}" and brace_depth == 0:
            return tokens, index + 1

        if char == "/" and index + 1 < length and code[index + 1] == "/":
            newline = re.search(r"[\n\r\u2028\u2029]", code[index + 2:])
            index = length if newline is None else index + 2 + newline.end()
            continue

        if char == "/" and index + 1 < length and code[index + 1] == "*":
            closing = code.find("*/", index + 2)
            index = length if closing < 0 else closing + 2
            continue

        if char in {"'", '"'}:
            tokens.append(_Token("literal", ""))
            index = _skip_string(code, index)
            continue

        if char == "`":
            nested, index = _skip_template(code, index, depth)
            tokens.extend(nested)
            tokens.append(_Token("literal", ""))
            continue

        if char == "/":
            previous = tokens[-1] if tokens else None
            # obj.return / expr / n 是除法，不能跳过中间的表达式。
            member = len(tokens) > 1 and tokens[-2].value == "."
            # if (...) /re/ 是语句，而 (i+1)/2 是除法。块尾和上下文关键字
            # 仍可能有歧义，不能以这样的 token 流证明计数循环安全。
            control = previous is not None and previous.value == ")" and after_control
            if previous and previous.value in ("}", "of", "await", "yield") and not member:
                tokens.append(_Token("literal", "<ambiguous-slash>"))
            if control or (_regex_allowed(previous) and not member):
                end = _regex_end(code, index)
                if end is not None:
                    tokens.append(_Token("literal", ""))
                    index = end
                    continue
        if char == "(":
            control_parens.append(bool(tokens) and tokens[-1].value in ("if", "while", "for", "with")
                                  and (len(tokens) < 2 or tokens[-2].value != "."))
        elif char == ")":
            after_control = control_parens.pop() if control_parens else False
        operator = _OPERATOR.match(code, index)
        if operator:
            tokens.append(_Token("punct", operator.group()))
            index = operator.end()
            continue

        if char == "{":
            brace_depth += 1
            tokens.append(_Token("punct", "{"))
            index += 1
            continue

        if char == "}":
            if stop_on_brace and brace_depth == 0:
                return tokens, index + 1
            if brace_depth > 0:
                brace_depth -= 1
            tokens.append(_Token("punct", "}"))
            index += 1
            continue

        match = _IDENT_RE.match(code, index)
        if match is not None:
            tokens.append(_Token("ident", match.group(), index))
            index = match.end()
            continue

        match = _NUMBER_RE.match(code, index)
        if match is not None:
            tokens.append(_Token("number", match.group()))
            index = match.end()
            continue

        tokens.append(_Token("punct", char, index))
        index += 1

    return tokens, index


def _skip_string(code: str, start: int) -> int:
    quote = code[start]
    index = start + 1
    while index < len(code):
        char = code[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return index


def _skip_template(code: str, start: int, depth: int) -> tuple[list[_Token], int]:
    tokens: list[_Token] = []
    index = start + 1
    while index < len(code):
        char = code[index]
        if char == "\\":
            index += 2
            continue
        if char == "`":
            return tokens, index + 1
        if char == "$" and index + 1 < len(code) and code[index + 1] == "{":
            if depth >= _MAX_TEMPLATE_DEPTH:
                return [_Token("punct", "\\")], len(code)
            nested, index = _scan(
                code, index + 2, stop_on_brace=True, depth=depth + 1
            )
            tokens.extend(nested)
            continue
        index += 1
    return tokens, index


def _regex_allowed(previous: _Token | None) -> bool:
    if previous is None:
        return True
    if previous.kind == "punct":
        return previous.value not in _REGEX_PREV_FORBIDDEN_PUNCT
    if previous.kind == "ident":
        return previous.value in _REGEX_PREV_KEYWORDS
    return False


def _regex_end(code: str, start: int) -> int | None:
    index = start + 1
    in_class = False
    while index < len(code):
        char = code[index]
        if char == "\\":
            index += 2
            continue
        if char in {"\n", "\r"}:
            return None
        if char == "[":
            in_class = True
            index += 1
            continue
        if char == "]":
            in_class = False
            index += 1
            continue
        if char == "/" and not in_class:
            index += 1
            while index < len(code) and code[index].isalpha():
                index += 1
            return index
        index += 1
    return None


def _is_member_or_key(tokens: tuple[_Token, ...], index: int) -> bool:
    previous = tokens[index - 1] if index > 0 else None
    following = tokens[index + 1] if index + 1 < len(tokens) else None
    if previous is not None and previous.kind == "punct" and previous.value == ".":
        return True
    return (
        previous is not None
        and previous.kind == "punct"
        and previous.value in {"{", ","}
        and following is not None
        and following.kind == "punct"
        and following.value == ":"
    )


__all__ = [
    "WORLD_DEPLOYMENT_ID",
    "GuardRules",
    "GuardRulesError",
    "GuardViolation",
    "check_code",
    "check_subscription",
    "check_subscription_signal",
    "load_guard_rules",
    "tokenize",
]
