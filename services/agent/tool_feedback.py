"""工具业务回执与单次调用计时，不向模型结果注入诊断字段。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


def result_failed(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    ok = data.get("ok")
    if isinstance(ok, bool):
        return not ok
    return bool(data.get("error")) or data.get("status") in (
        "failed", "error", "unknown", "denied", "not_executed", "timeout", "unavailable",
        "rejected", "disabled", "cancelled", "partial",
    )


@dataclass
class ToolTiming:
    """相邻标记间的耗时；只记录实际经过的阶段，不把网关耗时当网络 RTT。"""

    wall_start: float = field(default_factory=time.time)
    _last: float = field(default_factory=time.monotonic)
    stages: dict[str, float] = field(default_factory=dict)

    def mark(self, stage: str) -> None:
        now = time.monotonic()
        self.stages[stage] = self.stages.get(stage, 0.0) + (now - self._last) * 1000
        self._last = now
