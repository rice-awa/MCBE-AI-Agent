"""有限计数循环的静态展开预算。与 Addon 的 loops.ts 共用验收夹具。"""

from __future__ import annotations

import re

_LIMIT = 256
_SAFE = 2**53 - 1
_BOUND = "for 边界不明：请用 let、明确的十进制安全整数和花括号"
_UPDATE = "for 更新不合法：同一计数器须沿比较方向每次加减 1"
_WRITE = "for 计数器可能被写入或重新绑定"
_BUDGET = "for 静态展开超过 256 次，请用 ctx.batch"
_INT = r"(-? ?(?:0|[1-9][0-9]{0,15}))"
_HEADER = re.compile(rf"let ([a-zA-Z_$][a-zA-Z_$0-9]*) = {_INT} ; \1 (<=?|>=?) {_INT} ; (.+)")
_WRITES = frozenset(
    [
        "=",
        "+=",
        "-=",
        "*=",
        "/=",
        "%=",
        "**=",
        "&=",
        "|=",
        "^=",
        "<<=",
        ">>=",
        ">>>=",
        "&&=",
        "||=",
        "??=",
        "++",
        "--",
        "of",
        "in",
    ]
)


def _pairs(words: list[str]) -> dict[int, int]:
    stack: list[int] = []
    pairs = {}
    for i, word in enumerate(words):
        if word in ("(", "[", "{"):
            stack.append(i)
        elif word in (")", "]", "}"):
            if not stack or "([{".index(words[stack[-1]]) != ")]}".index(word):
                return {}
            start = stack.pop()
            pairs[start] = i
            pairs[i] = start
    return {} if stack else pairs


def _written(words: list[str], pairs: dict[int, int], start: int, end: int, name: str) -> bool:
    # 对解构和带括号的左值，保守拒绝整个目标中出现该名字的情况。
    last = start
    for i in range(start + 1, end):
        word = words[i]
        if word == name:
            last = i
            if (
                words[i - 1] in ("++", "--", "let", "var", "const", "class", "function")
                or words[i + 1] in _WRITES
            ):
                return True
        if (
            word in (")", "]", "}")
            and pairs[i] < last
            and (words[i + 1] in _WRITES or words[pairs[i] - 1] in ("++", "--"))
        ):
            return True
    return False


def _iterable(words: list[str], pairs: dict[int, int], begin: int, end: int) -> bool:
    # 只看顶层，避免把初始化表达式中的 in 或回调内的分号当成循环分隔符。
    found = False
    i = begin + 1
    while i < end:
        if words[i] == ";":
            return False
        if words[i] in ("in", "of"):
            found = True
        i = pairs.get(i, i) + 1
    return found


def loop_error(words: list[str], source: str) -> str | None:
    ambiguous = "<ambiguous-slash>" in words
    # 词法歧义可能吞掉整个循环，不能仅凭 token 中缺少 for 放行。
    if ambiguous and len(re.findall(r"\bfor\b", source, re.ASCII)) > words.count("for"):
        return _BOUND
    if "for" not in words:
        return None
    pairs = _pairs(words)
    total = 0
    # (块结束下标, 累积倍率)；None 表示无法静态计数的迭代。
    stack: list[tuple[int, int | None]] = []
    for i, token in enumerate(words):
        while stack and i > stack[-1][0]:
            stack.pop()
        # 调用参数中的回调次数未知（包括别名和计算属性），不依赖方法名清单。
        if (
            token == "("
            and i
            and i in pairs
            and (
                words[i - 1] in (")", "]", ".")
                or re.fullmatch(r"[A-Za-z_$0-9\u0080-\U0010ffff]+", words[i - 1])
            )
        ):
            stack.append((pairs[i], None))
        if token != "for":
            continue
        begin = i + 1
        if words[begin : begin + 1] == ["await"]:
            begin += 1
        if begin not in pairs or words[begin] != "(":
            return _BOUND
        end = pairs[begin]
        header = words[begin + 1 : end]
        block = end + 1
        if _iterable(words, pairs, begin, end):
            # 无块的迭代语句无法可靠定位末尾，不给后续计数循环放行。
            stack.append((pairs[block] if words[block : block + 1] == ["{"] else len(words), None))
            continue
        factor = stack[-1][1] if stack else 1
        if ambiguous or factor is None or begin != i + 1 or words[block : block + 1] != ["{"]:
            return _BOUND
        match = _HEADER.fullmatch(" ".join(header))
        if not match:
            return _BOUND
        name, first, op, stop, step = match.groups()
        a, b = int(first.replace(" ", "")), int(stop.replace(" ", ""))
        sign = "+" if op.startswith("<") else "-"
        if step not in (f"{name} {sign}{sign}", f"{sign}{sign} {name}", f"{name} {sign}= 1"):
            return _UPDATE
        count = max(0, (b - a if sign == "+" else a - b) + int("=" in op))
        if max(abs(a), abs(b), abs(a + count if sign == "+" else a - count)) > _SAFE:
            return _BOUND
        expanded = count * factor
        total += expanded
        if total > _LIMIT:
            return _BUDGET
        if _written(words, pairs, block, pairs[block], name):
            return _WRITE
        stack.append((pairs[block], expanded))
    return None
