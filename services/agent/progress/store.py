"""按世界、玩家和对话绑定唯一活动任务；计划 CAS 与操作日志共享事务。"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from uuid import uuid4

from services.agent.reminders import Reminder

_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError)
_UNAVAILABLE = "无法保存任务检查点，已暂停写入。"
_RESUME = re.compile(
    r"^(?:(?:好[的啊]?|现在|请|麻烦|帮我|你|我们|可以|那就|那)[，,、\s]*)*"
    r"(?:继续|接着|续做|接上|完成刚才|恢复任务|接续|(?:please\s+)?(?:continue|resume)\b)",
    re.I,
)
_QUERY = re.compile(
    r"做到哪|进度如何|查进度|进展如何|状态如何|怎么样了|完成了[吗没]|先别|暂停|"
    r"(?:不|别|勿|禁止|无需|停止)[^，,。！？!?]{0,8}(?:继续|接着|续做|恢复|施工|写入|修改|执行)|"
    r"(?:继续|接着|续做|恢复任务).*(?:[吗么？?]|还剩|能否|是否|如何|进度|状态)|"
    r"停下|只[问看读]|可以继续吗|能继续吗|^(?:你好|在吗|嗨|谢谢|hi|hello|thanks)[！!。？，? ]*$|"
    r"\b(?:status|progress|stop|pause|don't|do not|not|never)\b.*\b(?:continue|resume)\b|"
    r"\b(?:status|progress|stop|pause)\b|(?:continue|resume).*[?？]", re.I,
)
_SENSITIVE = re.compile(
    r"密码|密钥|凭据|口令|#登录|token\b|password|secret|api[_-]?key|bearer\s|sk-[\w-]+|"
    r"eyJ[\w-]+\.[\w-]+\.|\x60{3}|<think>|=>|[{};]|\b(?:import|function|const|let|var|class|def)\s",
    re.I,
)


def summary(value: str, limit: int = 256) -> str:
    text = _SENSITIVE.split(value, maxsplit=1)[0]
    return " ".join(text.split())[:limit].replace("<", "＜").replace(">", "＞")


def error(message: str) -> dict[str, object]:
    return {"ok": False, "status": "blocked", "message": message}


@dataclass
class Task:
    goal: str
    admin: bool
    id: str = field(default_factory=lambda: uuid4().hex)
    revision: int = 0
    instructions: list[str] = field(default_factory=list)
    steps: list[dict[str, str]] = field(default_factory=list)
    operations: list[dict[str, str]] = field(default_factory=list)

    def pending(self) -> list[dict[str, str]]:
        return [op for op in self.operations if op["state"] in ("unknown", "partial")]

    def view(self) -> dict[str, object]:
        def public(op: dict[str, str]) -> dict[str, str]:
            return {k: v for k, v in op.items() if k != "signature"}

        return {
            "ok": True, "task_id": self.id, "goal": self.goal, "revision": self.revision,
            "instructions": self.instructions, "steps": self.steps,
            "unresolved": [public(op) for op in self.pending()],
            "recent": [public(op) for op in self.operations[-12:]],
        }


@dataclass
class ProgressStore:
    path: Path

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.1)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS progress_v1 (world TEXT, player TEXT, "
                "conversation TEXT, owner TEXT, task TEXT, PRIMARY KEY(world,player,conversation))"
            )
            db.execute("BEGIN IMMEDIATE")
            yield db

    async def bind(
        self, *, world_id: str | None, player_name: str, conversation_id: str,
        is_admin: bool, prompt: str,
    ) -> ProgressRun:
        text = prompt.strip()
        query = bool(_QUERY.search(text))
        run = ProgressRun(
            self, (world_id or "", player_name, conversation_id),
            Task(summary(prompt, 512), is_admin), query,
            not query and bool(_RESUME.match(text)),
        )
        if not all(run.scope):
            run.blocked = "当前世界或会话身份不明，不能恢复或写入。"
        else:
            try:
                await asyncio.to_thread(run.claim)
            except _ERRORS:
                run.blocked = _UNAVAILABLE
        return run


@dataclass
class ProgressRun:
    store: ProgressStore
    scope: tuple[str, str, str]
    task: Task
    query: bool
    resume: bool
    owner: str = field(default_factory=lambda: uuid4().hex)
    blocked: str = ""
    restored: bool = False
    touched: bool = False
    reads: set[str] = field(default_factory=set)
    dispatch_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # 单个写调用的宿主绑定信息，仅在 dispatch_lock 内使用，不由模型传参。
    execution_id: str = ""
    workspace_code: str | None = field(default=None, repr=False)

    def claim(self) -> None:
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT task FROM progress_v1 WHERE world=? AND player=? AND conversation=?",
                self.scope,
            ).fetchone()
            if not row:
                if self.resume:
                    self.blocked = "当前世界与对话没有可续做的任务，请先确认目标。"
                return
            task = Task(**json.loads(row[0]))
            if task.admin != self.task.admin:
                self.blocked = "权限已变化，不能读取或恢复旧任务。"
                return
            db.execute(
                "UPDATE progress_v1 SET owner=? WHERE world=? AND player=? AND conversation=?",
                (self.owner, *self.scope),
            )
            self.task = task
            self.restored = True

    def reminder(self) -> Reminder | None:
        if self.blocked:
            if not self.scope[0] and not self.resume:
                return None
            return Reminder("progress", self.blocked, priority=100)
        if not self.restored:
            return None
        task = self.task
        recent = "；".join(
            f"{op['tool']} {op.get('target', '')[:48]} {op['state']}"
            for op in task.operations[-4:]
        )
        return Reminder(
            "progress",
            f"待续目标：{task.goal}。最新补充：{'；'.join(task.instructions[-2:])}。"
            f"最近操作：{recent}。未决 {len(task.pending())} 项。"
            "先读 todo；查询或闲聊只回答，不恢复施工。明确续做时先只读核实文件版本、"
            "同键部署和世界效果，仅补缺口。未知或部分生效不可重放，回执不是效果验证。",
            priority=100,
        )

    def _change(
        self, mutate: Callable[[Task], dict[str, object]], *, close: bool = False,
    ) -> dict[str, object]:
        if self.blocked:
            return error(self.blocked)
        try:
            with self.store.transaction() as db:
                row = db.execute(
                    "SELECT owner,task FROM progress_v1 WHERE world=? AND player=? AND conversation=?",
                    self.scope,
                ).fetchone()
                if row:
                    if row[0] != self.owner:
                        return error("任务已有新的运行，请重读进度。")
                    task = Task(**json.loads(row[1]))
                elif self.restored or self.touched:
                    return error("原任务已结束。")
                else:
                    task = Task(self.task.goal, self.task.admin, self.task.id)
                result = mutate(task)
                if not result.get("ok"):
                    return result
                if close:
                    db.execute(
                        "DELETE FROM progress_v1 WHERE world=? AND player=? AND conversation=?",
                        self.scope,
                    )
                else:
                    db.execute(
                        "INSERT OR REPLACE INTO progress_v1 VALUES (?,?,?,?,?)",
                        (*self.scope, self.owner, json.dumps(asdict(task), ensure_ascii=False)),
                    )
                db.commit()
                self.task = task
                self.touched = True
                return result
        except _ERRORS:
            self.blocked = _UNAVAILABLE
            return error(self.blocked)

    def steer(self, text: str) -> bool:
        if not self.scope[0]:
            return not self.resume

        def append(task: Task) -> dict[str, object]:
            task.instructions.append(summary(text))
            return {"ok": True}

        return bool(self._change(append)["ok"])

    async def read(self) -> dict[str, object]:
        return error(self.blocked) if self.blocked else self.task.view()

    async def update(
        self, expected: int, steps: list[dict[str, str]],
    ) -> dict[str, object]:
        def merge(task: Task) -> dict[str, object]:
            if task.revision != expected:
                return {**task.view(), "ok": False, "status": "conflict"}
            changes = [{k: summary(v) for k, v in step.items()} for step in steps]
            ids = {step["id"] for step in changes}
            if len(ids) != len(changes) or "" in ids or not all(s["title"] for s in changes):
                return error("步骤 ID 需唯一，ID 和标题不能为空。")
            task.steps = changes + [s for s in task.steps if s["id"] not in ids]
            task.revision += 1
            return task.view()

        if self.query or (self.restored and not self.resume):
            return error("未确认续做，本轮只读。")
        return await asyncio.to_thread(self._change, merge)

    async def record(self, operation: dict[str, str]) -> dict[str, object]:
        def save(task: Task) -> dict[str, object]:
            for i, op in enumerate(task.operations):
                if op["id"] == operation["id"]:
                    if op["state"] != "unknown":
                        return error("该操作已有回执。")
                    task.operations[i] = operation
                    return {"ok": True}
            task.operations.append(operation)
            return {"ok": True}

        return await asyncio.to_thread(self._change, save)

    async def finish(self, *, success: bool) -> str | None:
        if not self.touched:
            return None
        if self.blocked:
            return self.blocked
        task = self.task
        unresolved = task.pending()
        if task.steps:
            complete = all(s["status"] == "done" for s in task.steps)
        else:
            # 无需计划的普通单次操作照常收尾；注册回执本身不能证明游戏已运行。
            complete = not any(op.get("execution_phase") == "registered" for op in task.operations)
        if success and not unresolved and complete:
            await asyncio.to_thread(self._change, lambda _: {"ok": True}, close=True)
            return self.blocked or None
        if success:
            return None
        done = [s["title"] for s in task.steps if s["status"] == "done"]
        text = f"计划已完成：{'、'.join(done[-2:])}。" if done and not unresolved else ""
        if unresolved:
            text += f"有 {len(unresolved)} 项操作尚未确认效果，需先核实。"
        return text + "进度已保存。回到这段对话说“继续”就能接着做。"
