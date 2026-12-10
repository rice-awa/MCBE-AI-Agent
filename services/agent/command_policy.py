"""Host-side Minecraft command policy.

The SDK and addon only execute commands; deciding which commands a caller may
run is the host's responsibility. This module keeps the check small and
deterministic: split compound commands, collect every entrypoint (including
``execute ... run <command>``), and compare against a configured denylist.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_SEPARATORS = re.compile(r"[;\n\r]+")


def _normalize(token: str) -> str:
    value = token.strip().lower()
    return value[1:] if value.startswith("/") else value


def command_entrypoints(command: str) -> list[str]:
    """Return the command entrypoints that a denylist must inspect.

    A leading slash is ignored. Compound commands separated by ``;`` or a
    newline contribute each segment. Tokens following ``run`` are also
    collected so ``execute as @a run setblock ...`` cannot hide a denied
    command behind ``execute``.
    """

    text = command.strip()
    if text.startswith("/"):
        text = text[1:].lstrip()
    if not text:
        return []

    entrypoints: list[str] = []
    for segment in _SEPARATORS.split(text):
        tokens = [token for token in segment.strip().split() if token]
        if not tokens:
            continue
        _append_entrypoint(entrypoints, tokens[0])
        for index, token in enumerate(tokens[:-1]):
            if token.lower() == "run":
                _append_entrypoint(entrypoints, tokens[index + 1])
    return entrypoints


def _append_entrypoint(entrypoints: list[str], token: str) -> None:
    """Normalize one entrypoint so stray ``/`` cannot hide a denied command."""

    normalized = _normalize(token)
    if normalized:
        entrypoints.append(normalized)


def find_denied_command(
    command: str, denylist: Iterable[str]
) -> str | None:
    """Return the first denied entrypoint, or ``None`` when allowed."""

    denied = {_normalize(item) for item in denylist if item and item.strip()}
    if not denied:
        return None
    for entrypoint in command_entrypoints(command):
        if entrypoint in denied:
            return entrypoint
    return None


__all__ = ["command_entrypoints", "find_denied_command"]
