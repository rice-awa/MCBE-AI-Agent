"""权限矩阵、来源解释与完整差异校验。"""

import json
import re
from pathlib import Path

import pytest

from config.settings import Settings
from services.permissions import NODES, PermissionConfigError, PermissionService

A = "9d511343-731e-4934-9e81-3942702a3b68"
B = "794c9286-d68b-4deb-875d-909b699680cd"
COMMAND = "mcai.command"
MODEL = "mcai.model"
MANAGE = "mcai.permissions"


def service(tmp_path, data, *, admins=(), dev=False):
    path = tmp_path / "permissions.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return PermissionService(
        Settings.model_validate(
            {
                "permissions": {"file": str(path)},
                "auth": {"admins": list(admins)},
                "dev_mode": dev,
            }
        )
    )


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("player", set()),
        ("builder", {MODEL, COMMAND}),
        ("developer", {MODEL, COMMAND, "mcai.script", "mcai.workspace", "mcai.workspace.export"}),
        (
            "admin",
            {
                MODEL,
                COMMAND,
                "mcai.script",
                "mcai.workspace",
                "mcai.workspace.export",
                "mcai.script.deploy",
                "mcai.broadcast",
                MANAGE,
            },
        ),
    ],
)
def test_matrix(tmp_path, role, expected):
    data = (
        {"users": {"Straße": {"role": role}}}
        if role != "admin"
        else {"users": {"Straße": {"permissions": {"mcai.*": False}}}}
    )
    p = service(tmp_path, data, admins=["  Straße  "] if role == "admin" else [])
    assert len(NODES) == 8
    assert p.capabilities(" STRASSE ", A) == expected
    for node in NODES:
        assert p.allows("straße", None, node) == (node in expected)
    assert p.allows("straße", A, "mcai.workspace", "mcai.script.deploy") == (role == "admin")
    assert "Straße" not in p.summary()


@pytest.mark.parametrize("dev", [False, True])
def test_only_real_admin_can_manage(tmp_path, dev):
    p = service(tmp_path, {"users": {"Alex": {"permissions": {"mcai.*": True}}}}, dev=dev)
    assert p.capabilities("Alex", None) == NODES.keys() - {MANAGE}
    assert p.capabilities("Other", None) == (NODES.keys() - {MANAGE} if dev else set())
    assert not p.check("admin", None, MANAGE).allowed
    with pytest.raises(PermissionConfigError):
        p.check("Alex", None, "mcai.unknown")


def test_priority_and_unknown_world(tmp_path):
    p = service(
        tmp_path,
        {
            "users": {
                "left": {"role": "builder", "permissions": {"mcai.*": False}},
                "right": {"role": "builder", "permissions": {"mcai.*": False, COMMAND: True}},
                "dev": {"role": "developer"},
                "global": {"permissions": {MODEL: False}},
                "local": {"role": "builder", "permissions": {COMMAND: True}},
                "child": {"permissions": {"mcai.script.deploy": True}},
            },
            "worlds": {
                A.upper(): {
                    "roles": {"builder": {"permissions": {COMMAND: False}}},
                    "users": {
                        "dev": {"role": "player"},
                        "global": {"role": "builder"},
                        "right": {"permissions": {COMMAND: True}},
                    },
                }
            },
        },
    )
    assert not p.check("left", B, COMMAND).allowed
    assert p.check("left", B, COMMAND).key == "mcai.*"
    assert p.check("right", B, COMMAND).key == COMMAND
    assert p.allows("right", None, COMMAND)
    assert not p.allows("dev", A, "mcai.script")
    assert not p.allows("global", A, MODEL)
    assert "全局个人" in p.check("global", A, MODEL).source
    assert "本世界角色 builder" in p.check("local", A, COMMAND).source
    assert not p.allows("local", A, COMMAND)
    assert p.allows("local", B, COMMAND)
    assert p.check("local", None, COMMAND).pending
    assert not p.allows("local", None, COMMAND)
    assert p.allows("local", None, MODEL)
    assert p.capabilities("child", None) == {"mcai.script.deploy"}
    assert not p.allows("child", A, "mcai.script", "mcai.script.deploy")


async def test_inheritance_and_explicit_denial(tmp_path):
    rules = {
        "roles": {
            "player": {"permissions": {MODEL: True}},
            "moderator": {"extends": "player"},
            "builder": {"permissions": {MODEL: False}},
        },
        "users": {"Steve": {"role": "moderator"}, "Alex": {"role": "builder"}},
    }
    p = service(tmp_path, rules, admins=["Root"])
    assert p.check("Steve", A, MODEL).chain == ("moderator", "player")
    assert "moderator → player" in p.role_info("moderator")
    assert "moderator" in p.roles()
    assert not p.allows("Alex", A, MODEL)
    for override in ({MODEL: False}, {}):
        rules["roles"]["moderator"]["permissions"] = override
        (tmp_path / "permissions.json").write_text(json.dumps(rules))
        await p.reload("Root", guard=lambda: True)
        assert p.allows("Steve", A, MODEL) == (not override)


@pytest.mark.parametrize(
    "bad",
    [
        "[]",
        "null",
        "{",
        '{"users":{},"users":{}}',
        '{"users":{"A":{"role":"builder","role":"player"}}}',
        {"typo": {}},
        {"users": []},
        {"users": {" ": {}}},
        {"users": {" Straße ": {}, "STRASSE": {}}},
        {"users": {"A": {"role": None}}},
        {"users": {"A": {"role": "admin"}}},
        {"users": {"A": {"role": "unknown"}}},
        {"roles": {"admin": {}}},
        {"roles": {"Builder": {}}},
        {"roles": {"player": {"extends": "builder"}}},
        {"roles": {"x": {}}},
        {"roles": {"x": {"extends": "admin"}}},
        {"roles": {"x": {"extends": ["player"]}}},
        {"roles": {"x": {"extends": "y"}, "y": {"extends": "x"}}},
        {"worlds": {A: {}, A.upper(): {}}},
        {"worlds": {A: {"roles": {"missing": {}}}}},
        {"worlds": {A: {"roles": {"player": {"extends": "developer"}}}}},
        *[
            {"worlds": {key: {}}}
            for key in (
                "bad",
                A.replace("-", ""),
                A.replace("4934", "1934"),
                A.replace("9e81", "0e81"),
            )
        ],
        *[
            {"users": {"A": {"permissions": {node: True}}}}
            for node in (MANAGE, "mcai.script.*", "command", "mcai.foo")
        ],
        *[
            {"roles": {"player": {"permissions": {COMMAND: value}}}}
            for value in (1, 0, None, "false", {}, [])
        ],
    ],
)
def test_reject_invalid_file(tmp_path, bad):
    with pytest.raises(PermissionConfigError, match="permissions.json"):
        service(tmp_path, bad)


def test_proposal_examples(tmp_path):
    source = Path(".trellis/design/proposals/permissions.md").read_text()
    examples = re.findall(r"```json\n(.*?)```", source, re.S)
    assert len(examples) >= 5
    for text in examples:
        raw = json.loads(text)
        if {"permissions", "auth"} & raw.keys():
            Settings.model_validate(raw)
        else:
            p = service(tmp_path, text)
            if "worlds" in raw:
                assert p.allows("Alex Wu", A, "mcai.broadcast", MODEL)
                assert not p.allows("Steve", A, COMMAND)
                assert p.allows("Steve", B, COMMAND)
