"""用真实临时目录验证快照、回执与磁盘在重载和竞争下保持一致。"""

import asyncio
import json
import threading

import pytest

from config.settings import Settings
from services.permissions import PermissionConfigError, PermissionService, service, store

A = "9d511343-731e-4934-9e81-3942702a3b68"
CMD = "mcai.command"
EXTERNAL = '{"users":{"External":{"role":"developer"}}}'


@pytest.fixture
def settings(tmp_path):
    return Settings.model_validate(
        {
            "permissions": {"file": str(tmp_path / "nested/permissions.json")},
            "auth": {"admins": ["Root", "Second"]},
        }
    )


def online():
    return True


async def grant(p, target="Steve", actor="Root", guard=online):
    return await p.update(actor, target, "role", role="builder", guard=guard)


async def test_first_write_idempotence_restart_and_scopes(settings):
    p = PermissionService(settings)
    path = settings.permissions.path
    await p.start()
    try:
        assert "内置" in p.summary()
        assert "player" in p.user_info("Steve", None)
        await p.reload("Root", guard=online)
        for action, kwargs in [("reset", {}), ("unset", {"node": CMD})]:
            assert "无变化" in await p.update("Root", "Steve", action, guard=online, **kwargs)
        assert not path.parent.exists()
        assert "builder" in await grant(p, "Alex Wu")
        assert json.loads(path.read_text()) == {"users": {"Alex Wu": {"role": "builder"}}}
        inode, version = path.stat().st_ino, p.version
        assert "无变化" in await grant(p, " alex WU ")
        assert (path.stat().st_ino, p.version) == (inode, version)
        assert PermissionService(settings).allows("Alex Wu", A, CMD)
        await p.update("Root", "Alex Wu", "set", node=CMD, value=False, guard=online)
        await p.update("Root", "Alex Wu", "role", role="developer", guard=online)
        assert not p.allows("Alex Wu", A, CMD)
        await p.update("Root", "Alex Wu", "set", world_id=A, node=CMD, value=True, guard=online)
        assert p.allows("Alex Wu", A, CMD)
        assert not p.allows("Alex Wu", None, CMD)
        await p.update("Root", "Alex Wu", "reset", guard=online)
        assert p.allows("Alex Wu", A, CMD)
        await p.update("Root", "Alex Wu", "unset", world_id=A, node=CMD, guard=online)
        assert json.loads(path.read_text()) == {}
        assert not p.allows("Alex Wu", A, CMD)
    finally:
        await p.stop()


@pytest.mark.parametrize(
    ("actor", "target", "action", "kwargs"),
    [
        ("Other", "Steve", "role", {"role": "builder"}),
        ("Root", " seconD ", "reset", {}),
        ("Root", "Steve", "role", {"role": "admin"}),
        ("Root", "Steve", "role", {"role": "missing"}),
        ("Root", "Steve", "set", {"node": CMD, "value": 1}),
        ("Root", "Steve", "reset", {"world_id": ""}),
        ("Root", "Steve", "set", {"node": "mcai.permissions", "value": False}),
        ("Root", "Steve", "unset", {"node": "mcai.permissions"}),
        ("Root", "Steve", "unset", {"node": "mcai.foo"}),
    ],
)
async def test_reject_without_creating(settings, actor, target, action, kwargs):
    settings.dev_mode = True
    p = PermissionService(settings)
    with pytest.raises(PermissionConfigError):
        await p.update(actor, target, action, guard=online, **kwargs)
    assert not settings.permissions.path.parent.exists()


async def test_concurrent_admins(settings):
    p = PermissionService(settings)
    await asyncio.gather(grant(p), grant(p, "Alex", "Second"))
    assert p.version == 3
    assert set(json.loads(settings.permissions.path.read_text())["users"]) == {"Steve", "Alex"}


async def test_manual_reload_bad_missing_conflict_and_recovery(settings):
    settings.permissions.watch_files = False
    path = settings.permissions.path
    p = PermissionService(settings)
    await p.start()
    assert p._task is None
    await grant(p)
    path.write_text(EXTERNAL)
    with pytest.raises(PermissionConfigError, match="重试"):
        await grant(p, "Other")
    assert p.allows("External", A, CMD) and not p.allows("Steve", A, CMD)
    assert path.read_text() == EXTERNAL
    version = p.version
    for bad in (b"{}x", b"\xff", b'{"roles":{"admin":{}}}', None):
        if bad is None:
            path.unlink()
        else:
            path.write_bytes(bad)
            with pytest.raises(PermissionConfigError):
                PermissionService(settings)
        with pytest.raises(PermissionConfigError, match="仍使用"):
            await p.reload("Root", guard=online)
        with pytest.raises(PermissionConfigError):
            await grant(p)
        assert p.version == version and p.allows("External", A, CMD)
        assert store.read(path) == bad
    path.write_text("{}")
    await p.reload("Root", guard=online)
    assert not p.allows("External", A, CMD)
    await grant(p)
    await p.stop()


async def wait_for(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.005)


async def test_watch_create_replace_recover_and_stop(settings, monkeypatch):
    monkeypatch.setattr(service, "_POLL_SECONDS", 0.005)
    p = PermissionService(settings)
    path = settings.permissions.path
    await p.start()
    try:
        path.parent.mkdir()
        path.write_text(EXTERNAL)
        await wait_for(lambda: p.allows("External", A, CMD))
        path.write_text("{")
        await wait_for(lambda: p._error)
        assert p.version == 2
        temp = path.with_suffix(".new")
        temp.write_text("{}")
        temp.replace(path)
        await wait_for(lambda: p.version == 3)
        assert not p.allows("External", A, CMD)
        await grant(p)
        path.unlink()
        await wait_for(lambda: p._error)
        assert p.version == 4 and p.allows("Steve", A, CMD)
        path.write_text(EXTERNAL)
        await wait_for(lambda: p.version == 5)
    finally:
        await p.stop()
    assert p._task is None and p.allows("External", A, CMD)


async def test_first_create_race(settings, monkeypatch):
    path = settings.permissions.path
    p = PermissionService(settings)

    def rival(src, dest):
        path.write_text(EXTERNAL)
        raise FileExistsError

    monkeypatch.setattr(service.os, "link", rival)
    with pytest.raises(PermissionConfigError, match="重试"):
        await grant(p)
    assert path.read_text() == EXTERNAL and p.allows("External", A, CMD)
    assert list(path.parent.iterdir()) == [path]


async def test_replace_failure_and_late_conflict(settings, monkeypatch):
    path = settings.permissions.path
    p = PermissionService(settings)
    await grant(p)
    old = path.read_bytes()

    def fail(src, dest):
        raise OSError("/sensitive/path")

    monkeypatch.setattr(service.os, "replace", fail)
    with pytest.raises(PermissionConfigError, match="保存失败") as error:
        await grant(p, "Other")
    assert "sensitive" not in str(error.value)
    assert path.read_bytes() == old and p.version == 2
    prepare = store.prepare

    def rival(dest, data):
        temp = prepare(dest, data)
        path.write_text(EXTERNAL)
        return temp

    monkeypatch.setattr(store, "prepare", rival)
    with pytest.raises(PermissionConfigError, match="重试"):
        await grant(p, "Other")
    assert path.read_text() == EXTERNAL and p.allows("External", A, CMD)
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("interrupt", ["cancel", "disconnect", "stop"])
async def test_prepare_interrupted(settings, monkeypatch, interrupt):
    path = settings.permissions.path
    p = PermissionService(settings)
    started, release = threading.Event(), threading.Event()
    prepare = store.prepare

    def delayed(dest, data):
        started.set()
        assert release.wait(5)
        return prepare(dest, data)

    monkeypatch.setattr(store, "prepare", delayed)
    connected = True
    task = asyncio.create_task(grant(p, guard=lambda: connected))
    await wait_for(started.is_set)
    if interrupt == "cancel":
        task.cancel()
    elif interrupt == "disconnect":
        connected = False
    else:
        stop = asyncio.create_task(p.stop())
        await wait_for(lambda: p._stopped)
        assert not stop.done()
    release.set()
    with pytest.raises(asyncio.CancelledError if interrupt == "cancel" else PermissionConfigError):
        await task
    if interrupt == "stop":
        await stop
    assert p.version == 1 and not list(path.parent.iterdir())


async def test_redacted_audit_and_logs(settings, monkeypatch, capsys):
    events = []
    monkeypatch.setattr(
        service, "record_step_event", lambda _, event, fields: events.append((event, fields))
    )
    p = PermissionService(settings)
    await grant(p)
    with pytest.raises(PermissionConfigError):
        await grant(p, actor="#login never-print")
    path = settings.permissions.path
    path.write_text('{"users":{"SecretUser":{"role":"never-print"}}}')
    with pytest.raises(PermissionConfigError):
        await p.reload("Root", guard=online)
    path.write_text(EXTERNAL)
    await p.reload("Root", guard=online)
    assert events[0][1]["target"] == "Steve" and "builder" in events[0][1]["after"]
    assert {"permission_reload_failed", "permission_update_rejected", "permission_reloaded"} <= {
        event for event, _ in events
    }
    output = str(events) + str(capsys.readouterr())
    for secret in ("never-print", "SecretUser", "External", str(path)):
        assert secret not in output
