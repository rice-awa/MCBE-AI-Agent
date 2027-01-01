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

from config.logging import get_logger
from config.redaction import LOGIN_MARKER

logger = get_logger(__name__)
_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError)
_UNAVAILABLE = "任务进度存储不可用。"
_CHANGED = "权限已变化，不能读取或恢复旧任务。请新建会话。"
_ACCESS_VERSION = 1
_SENSITIVE = re.compile(
    rf"密码|密钥|凭据|口令|{LOGIN_MARKER.pattern}|token\b|password|secret|api[_-]?key|bearer\s|sk-[\w-]+|"
    r"eyJ[\w-]+\.[\w-]+\.|\x60{3}|<think>|=>|[{};]|\b(?:import|function|const|let|var|class|def)\s",
    re.I,
)


def summary(value: str, limit: int = 256, *, preserve_spacing: bool = False) -> str:
    text = _SENSITIVE.split(value, maxsplit=1)[0]
    text = text.strip() if preserve_spacing else " ".join(text.split())
    return text[:limit].replace("<", "＜").replace(">", "＞")


def error(message: str) -> dict[str, object]:
    return {"ok": False, "status": "blocked", "message": message}


def _access(nodes: frozenset[str], tools: frozenset[str], allow_commands: bool) -> list[str]:
    """身份、角色和策略版本不是能力。只计入该玩家能使用的业务开关。"""
    effective = set(nodes - {"mcai.permissions"})
    if "mcai.command" in nodes and "run_command" in tools:
        effective.add("run_command")
    if "mcai.workspace" in nodes:
        effective.update(tools & {"workspace_files", "workspace_status", "run_workspace"})
        if "mcai.workspace.export" in nodes and "export_workspace" in tools:
            effective.add("export_workspace")
    if "mcai.script" in nodes:
        effective.update(tools & {
            "execute_js", "subscribe_js", "unsubscribe_js", "list_js_subscriptions",
            "list_js_deployments", "disable_js_deployment", "delete_js_deployment",
        })
        if "mcai.script.deploy" in nodes and "put_js_deployment" in tools:
            effective.add("put_js_deployment")
        if allow_commands and "mcai.command" in nodes:
            effective.add("ctx.cmd")
    return sorted(effective)


@dataclass
class Task:
    goal: str
    capabilities: list[str]
    access_version: int = _ACCESS_VERSION
    id: str = field(default_factory=lambda: uuid4().hex)
    revision: int = 0
    instructions: list[str] = field(default_factory=list)
    steps: list[dict[str, str]] = field(default_factory=list)
    operations: list[dict[str, str]] = field(default_factory=list)

    def pending(self) -> list[dict[str, str]]:
        return [op for op in self.operations if op["state"] in ("unknown", "partial")]

    def view(self) -> dict[str, object]:
        def public(op: dict[str, str]) -> dict[str, str]:
            return {k: v for k, v in op.items() if k not in ("signature", "exact_schedule")}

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
        prompt: str, capabilities: Callable[[], frozenset[str]],
        initial_capabilities: frozenset[str] | None = None,
        enabled_tools: frozenset[str] = frozenset(), allow_commands: bool = False,
    ) -> ProgressRun:
        initial = initial_capabilities if initial_capabilities is not None else capabilities()
        run = ProgressRun(
            self, (world_id or "", player_name, conversation_id),
            Task(summary(prompt, 512), _access(initial, enabled_tools, allow_commands)),
            current_access=lambda: _access(capabilities(), enabled_tools, allow_commands),
        )
        if not all(run.scope):
            run.blocked = "当前世界或会话身份不明，无法读写任务进度。"
        else:
            try:
                await asyncio.to_thread(run.claim)
            except _ERRORS as exc:
                run._storage_error(exc)
        return run


@dataclass(frozen=True)
class ScriptDispatch:
    execution_id: str
    workspace_code: str | None = field(default=None, repr=False)


@dataclass
class ProgressRun:
    store: ProgressStore
    scope: tuple[str, str, str]
    task: Task
    current_access: Callable[[], list[str]]
    owner: str = field(default_factory=lambda: uuid4().hex)
    blocked: str = ""
    restored: bool = False
    touched: bool = False
    record_failed: bool = False
    dispatch_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # 单个写调用的宿主绑定信息，仅在 dispatch_lock 内使用，不由模型传参。
    dispatch: ScriptDispatch | None = None

    @property
    def execution_id(self) -> str:
        return self.dispatch.execution_id if self.dispatch else ""

    @property
    def workspace_code(self) -> str | None:
        return self.dispatch.workspace_code if self.dispatch else None

    def can_access(self) -> bool:
        return not self.blocked and self.current_access() == self.task.capabilities

    def claim(self) -> None:
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT task FROM progress_v1 WHERE world=? AND player=? AND conversation=?",
                self.scope,
            ).fetchone()
            if not row:
                return
            saved = json.loads(row[0])
            if (saved.get("access_version") != _ACCESS_VERSION
                    or saved.get("capabilities") != self.task.capabilities or not self.can_access()):
                self.blocked = _CHANGED
                return
            task = Task(**saved)
            db.execute(
                "UPDATE progress_v1 SET owner=? WHERE world=? AND player=? AND conversation=?",
                (self.owner, *self.scope),
            )
            self.task = task
            self.restored = True

    def _storage_error(self, exc: Exception) -> None:
        self.blocked = _UNAVAILABLE
        logger.warning(
            "checkpoint_store_failed", error_type=type(exc).__name__,
            player_name=self.scope[1], conversation_id=self.scope[2],
        )

    def _change(
        self, mutate: Callable[[Task], dict[str, object]], *, close: bool = False,
        receipt_for: str | None = None,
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
                        return error("任务已有新的运行。")
                    task = Task(**json.loads(row[1]))
                elif self.restored or self.touched:
                    return error("原任务已结束。")
                else:
                    task = Task(self.task.goal, self.task.capabilities, id=self.task.id)
                # 撤权后只能补全已登记的在途操作，不能追加新意图或删除任务。
                if not self.can_access() and not any(
                    op["id"] == receipt_for and op["state"] == "unknown" for op in task.operations
                ):
                    return error(_CHANGED)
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
        except _ERRORS as exc:
            self._storage_error(exc)
            return error(self.blocked)

    def steer(self, text: str) -> bool:
        def append(task: Task) -> dict[str, object]:
            task.instructions.append(summary(text))
            return {"ok": True}

        return bool(self._change(append)["ok"])

    async def read(self) -> dict[str, object]:
        return self.task.view() if self.can_access() else error(self.blocked or _CHANGED)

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

        return await asyncio.to_thread(self._change, merge)

    async def record(self, operation: dict[str, str], *, receipt: bool = False) -> dict[str, object]:
        def save(task: Task) -> dict[str, object]:
            for i, op in enumerate(task.operations):
                if op["id"] == operation["id"]:
                    if op["state"] != "unknown":
                        return error("该操作已有回执。")
                    task.operations[i] = operation
                    return {"ok": True}
            task.operations.append(operation)
            return {"ok": True}

        return await asyncio.to_thread(
            self._change, save, receipt_for=operation["id"] if receipt else None,
        )

    async def try_record(self, operation: dict[str, str], stage: str) -> None:
        """工具的检查点独立于执行结果；只对外报告本轮首个记录故障。"""
        try:
            result = await self.record(operation, receipt=stage == "receipt")
            if result["ok"]:
                return
        except Exception as exc:
            self._storage_error(exc)
        if not self.record_failed:
            self.record_failed = True
            logger.warning(
                "checkpoint_record_failed", stage=stage, tool=operation["tool"],
                response_id=operation.get("turn_id"), operation_id=operation["id"],
            )

    async def finish(self, *, success: bool) -> str | None:
        if self.record_failed:
            return "进度保存失败。"
        if not self.blocked and not self.can_access():
            return _CHANGED
        if not self.touched:
            return None
        if self.blocked:
            return "进度保存失败。"
        task = self.task
        unresolved = task.pending()
        if task.steps:
            complete = all(s["status"] == "done" for s in task.steps)
        else:
            # 无需计划的普通单次操作照常收尾；注册回执本身不能证明游戏已运行。
            complete = not any(op.get("execution_phase") == "registered" for op in task.operations)
        if success and not unresolved and complete:
            result = await asyncio.to_thread(self._change, lambda _: {"ok": True}, close=True)
            if not result["ok"]:
                return "进度保存失败。"
        return None
