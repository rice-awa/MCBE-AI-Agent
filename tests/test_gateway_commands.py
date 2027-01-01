"""SDK 首词、固定路径冲突与参数边界。"""

from dataclasses import replace
from pathlib import Path

import pytest

from config.settings import Settings
from services.auth.jwt_handler import JWTHandler
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.commands import Access, Arguments, Commands, contains_login
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import build_gateway_settings


@pytest.fixture(scope="module")
def commands(tmp_path_factory: pytest.TempPathFactory) -> Commands:
    settings = Settings()
    root: Path = tmp_path_factory.mktemp("commands")
    settings.storage.tokens_file = root / "tokens.json"
    return HostCommandHandlers(
        settings=settings,
        jwt_handler=JWTHandler(settings),
        sessions=HostSessionStore(),
        buses=EventBusRegistry(),
        agent_app=None,
        flow=build_gateway_settings(settings).flow,
    ).commands


def test_sdk_whole_word_roots(commands: Commands) -> None:
    assert {key for key, _, _ in commands.registry.list_all_commands()} == {
        "AI",
        "#login",
        "#help",
        "#session",
        "#model",
        "#stop",
        "#broadcast",
        "#perms",
        "#new",
        "#list",
        "#resume",
        "#models",
        "#use",
    }
    for message in (
        "#news",
        "#stopwatch",
        "AI你好",
        "ai hi",
        "Assistant conv list",
        "#登录",
        "#广播",
        "#permsfoo",
        "@ai hi",
        "stop",
        "#NEW",
    ):
        assert commands.registry.resolve_parsed(message) is None


@pytest.mark.parametrize(
    ("path", "shortcut", "arguments", "expected"),
    [
        ("#login", None, "Test@AI 123", {"password": "Test@AI 123"}),
        ("AI", None, "对话 list", {"content": "对话 list"}),
        ("#help", None, "", {"group": ""}),
        ("#help", None, "session", {"group": "session"}),
        ("#session new", "#new", "", {}),
        ("#session list", "#list", "", {}),
        ("#session resume", "#resume", "2", {"conversation_id": "2"}),
        ("#model list", "#models", "", {}),
        ("#model use", "#use", "list", {"name": "list"}),
        ("#model use", "#use", "My  Model", {"name": "My  Model"}),
        ("#stop", None, "", {}),
        ("#broadcast status", None, "", {}),
        ("#broadcast on", None, "", {}),
        ("#broadcast off", None, "", {}),
        ("#broadcast player", None, '"Ann Li" on', {"name": "Ann Li", "enabled": True}),
        ("#broadcast player", None, "BOB off", {"name": "BOB", "enabled": False}),
        ("#broadcast reset", None, "", {}),
    ],
)
def test_command_paths(
    commands: Commands, path: str, shortcut: str | None, arguments: str, expected: dict[str, object]
) -> None:
    definition = next(item for item in commands.definitions if item.path == path)
    assert definition.shortcut == shortcut
    for spelling in [path, shortcut] if shortcut else [path]:
        parsed = commands.registry.resolve_parsed(f"{spelling}\t{arguments}")
        assert parsed is not None
        command, text = commands.match(parsed)
        assert command is definition
        assert command.args.parse(text) == expected


@pytest.mark.parametrize(
    "message",
    [
        "AI",
        "#login",
        "#help #model",
        "#help session new",
        "#model",
        "#model use",
        "#use",
        "#session clear",
        "#session switch 1",
        "#session new extra",
        "#list now",
        "#models 1",
        "#resume",
        "#resume 0",
        "#resume -1",
        "#resume +1",
        "#resume c-1",
        "#resume 1 2",
        "#stop Alice",
        "#broadcast world reset",
        "#broadcast all on",
        "#broadcast global all on",
        "#broadcast on extra",
        "#broadcast off now",
        "#broadcast status now",
        "#broadcast reset 1",
        "#broadcast player Bob",
        '#broadcast player "" on',
        '#broadcast player "  " on',
        '#broadcast player "Ann Li on',
        '#broadcast player Ann" off',
        '#broadcast player "Ann"off',
        "#broadcast player Ann Li off",
        "#broadcast player Bob on extra",
        "#broadcast player 'Ann Li' on",
    ],
)
def test_invalid_arguments(commands: Commands, message: str) -> None:
    parsed = commands.registry.resolve_parsed(message)
    assert parsed is not None
    command, text = commands.match(parsed)
    assert command is None or command.args.parse(text) is None


def test_invalid_declarations_fail_at_startup(commands: Commands) -> None:
    new, listing, resume = commands.visible("session", authenticated=True, has_node=lambda _: False)
    assert new.access is Access.PLAYER
    for invalid, path in [
        (new, "#session new"),
        (replace(listing, shortcut="#new"), "#new"),
        (replace(listing, shortcut="#session"), "#session"),
        (replace(resume, path="#session resume last"), "#session resume"),
        (replace(resume, path="#session", args=Arguments.TEXT), "#session"),
        (replace(listing, access=None), "#session list"),  # type: ignore[arg-type]
        (replace(listing, callback=None), "#session list"),  # type: ignore[arg-type]
    ]:
        with pytest.raises(ValueError, match=path):
            Commands((new, resume, invalid))


def test_login_markers_protect_credentials_without_matching_longer_words() -> None:
    for message in (
        "#登录：Secret@ai",
        "AI #login＝Pass",
        "#login:Pass@ai",
        "AI #LOGIN=Pass",
        "@ai#登录 Pass",
        "#login\tPass",
    ):
        assert contains_login(message)
    assert not contains_login("AI #loginfoo Test")
