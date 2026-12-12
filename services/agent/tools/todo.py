"""模型只管理计划，不能选择任务所有者或改写执行回执。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from pydantic_ai import RunContext

from services.agent.tools.deps import AgentDeps


@dataclass
class TodoStep:
    id: str
    title: str
    status: Literal["pending", "in_progress", "blocked", "done"]
    next_step: str = ""
    evidence: str = ""


async def todo(
    ctx: RunContext[AgentDeps],
    action: Literal["read", "update"] = "read",
    expected_revision: int | None = None,
    steps: list[TodoStep] | None = None,
) -> dict[str, object]:
    """读写本对话当前任务。多步工作先读计划和宿主证据；简单问答无需调用。

    Args:
        action: read 读取目标、补充、计划、未决操作和最近回执；update 合并步骤。
        expected_revision: update 必填，取自最近读取的 revision，冲突时按返回版本合并。
        steps: 按 id 新增或替换步骤，按提交顺序排在前面，未提交项保留。可拆分、
            重排和重新打开。next_step 写下一步，evidence 引用操作 ID 或简短验证依据，
            不填写源码、凭据、思考过程。done 不能消除未知结果，收到回执不等于效果通过。
    """

    run = ctx.deps.progress
    if run is None:
        return {"ok": False, "status": "unavailable"}
    if action == "read":
        return await run.read()
    if expected_revision is None or not steps:
        return {"ok": False, "status": "invalid", "message": "更新需提供修订号和步骤。"}
    return await run.update(expected_revision, [asdict(step) for step in steps])
