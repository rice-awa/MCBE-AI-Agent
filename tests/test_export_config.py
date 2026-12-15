"""``agent.workspace.export`` 配置：默认值、开关关系、模板资产与 CLI 展示。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from cli import cli
from config.settings import ExportConfig, Settings, get_settings

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "config" / "templates" / "addon"

EXPECTED_EXAMPLE = {
    "enabled": False,
    "template_dir": "config/templates/addon",
    "output_dir": "data/exports",
    "server_id": "default",
    "entry": "src/main.ts",
    "esbuild_path": "esbuild",
    "compile_timeout_seconds": 60,
    "max_export_bytes": 8388608,
    "keep_exports": 5,
    "include_pack_icon": True,
    "script_eval": False,
    "pack_name_prefix": "mcbe-ai-export",
}


def test_defaults_are_disabled_and_bounded() -> None:
    config = Settings().agent.workspace.export

    assert isinstance(config, ExportConfig)
    assert config.enabled is False
    assert config.template_dir == Path("config/templates/addon")
    assert config.output_dir == Path("data/exports")
    assert config.server_id == "default"
    assert config.entry == "src/main.ts"
    assert config.esbuild_path == "esbuild"
    assert config.compile_timeout_seconds == 60.0
    assert config.max_export_bytes == 8_388_608
    assert config.keep_exports == 5
    assert config.include_pack_icon is True
    assert config.script_eval is False
    assert config.pack_name_prefix == "mcbe-ai-export"


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="export"):
        Settings.model_validate(
            {"agent": {"workspace": {"export": {"allow_network": True}}}}
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"compile_timeout_seconds": 0},
        {"max_export_bytes": 0},
        {"keep_exports": 0},
        {"entry": "  "},
        {"server_id": "a/b"},
        {"pack_name_prefix": "../escape"},
        {"enabled": "yes"},
    ],
)
def test_invalid_values_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="export"):
        Settings.model_validate(
            {"agent": {"workspace": {"export": overrides}}}
        )


def test_enabled_requires_workspace() -> None:
    with pytest.raises(ValidationError, match="workspace"):
        Settings.model_validate(
            {
                "agent": {
                    "workspace": {
                        "enabled": False,
                        "export": {
                            "enabled": True,
                            "template_dir": str(TEMPLATES),
                        },
                    }
                }
            }
        )


def test_enabled_requires_complete_template_directory(tmp_path: Path) -> None:
    broken = tmp_path / "templates"
    (broken / "runtime").mkdir(parents=True)

    with pytest.raises(ValidationError, match="template_dir"):
        Settings.model_validate(
            {
                "agent": {
                    "workspace": {
                        "enabled": True,
                        "export": {
                            "enabled": True,
                            "template_dir": str(broken),
                        },
                    }
                }
            }
        )


def test_disabled_skips_template_validation(tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {
            "agent": {
                "workspace": {
                    "export": {
                        "enabled": False,
                        "template_dir": str(tmp_path / "missing"),
                    }
                }
            }
        }
    )

    assert settings.agent.workspace.export.enabled is False


def test_example_config_declares_export_block() -> None:
    data = json.loads(
        (ROOT / "config.example.json").read_text(encoding="utf-8")
    )

    assert data["agent"]["workspace"]["export"] == EXPECTED_EXAMPLE


def test_compat_versions_are_complete_and_valid() -> None:
    compat = json.loads(
        (ROOT / "config/templates/addon/compat.json").read_text(
            encoding="utf-8"
        )
    )

    min_engine = compat["min_engine_version"]
    assert isinstance(min_engine, list)
    assert len(min_engine) == 3
    assert all(type(item) is int and item >= 0 for item in min_engine)

    modules = compat["minecraft_modules"]
    assert isinstance(modules, dict)
    assert modules
    for name, version in modules.items():
        assert isinstance(name, str) and name.startswith("@minecraft/")
        assert isinstance(version, str) and version.strip()
    assert "@minecraft/server" in modules


def _example_config(tmp_path: Path, **workspace_overrides: object) -> None:
    data = json.loads(
        (ROOT / "config.example.json").read_text(encoding="utf-8")
    )
    data["providers"] = {
        "default": "main",
        "main": {
            "protocol": "openai-chat-completions",
            "model": "test-model",
            "api_key": None,
            "base_url": None,
            "timeout": 30,
            "context_window": 128000,
        },
    }
    data["agent"]["workspace"].update(workspace_overrides)
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")


def test_info_shows_disabled_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    get_settings.cache_clear()
    _example_config(tmp_path)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "工作区导出: 未启用" in result.output
    assert "模板目录: config/templates/addon" in result.output
    assert "产物目录: data/exports/default/<world_id> / 保留 5 份" in result.output
    assert "esbuild: esbuild" in result.output
    assert "导出工具: 未启用" in result.output


def test_info_shows_enabled_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    get_settings.cache_clear()
    _example_config(
        tmp_path,
        enabled=True,
        export={
            "enabled": True,
            "template_dir": str(TEMPLATES),
            "output_dir": str(tmp_path / "exports"),
            "server_id": "world-a",
            "esbuild_path": "/opt/esbuild/bin/esbuild",
            "keep_exports": 2,
        },
    )

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "工作区导出: 已启用" in result.output
    assert "模板目录: " + str(TEMPLATES) in result.output
    assert f"产物目录: {tmp_path / 'exports' / 'world-a'}/<world_id> / 保留 2 份" in result.output
    assert "/opt/esbuild/bin/esbuild" in result.output
    assert "导出工具: export_workspace" in result.output


def test_compat_matches_product_addon_engine_baseline() -> None:
    """导出模板与产品 addon 必须声明同一个引擎基线和模块版本。"""

    compat = json.loads(
        (TEMPLATES / "compat.json").read_text(encoding="utf-8")
    )
    addon_dir = ROOT / "MCBE-AI-Agent-addon"
    behavior = json.loads(
        (
            addon_dir
            / "behavior_packs"
            / "MCBE-AI-Agent"
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    package = json.loads(
        (addon_dir / "package.json").read_text(encoding="utf-8")
    )

    assert compat["min_engine_version"] == behavior["header"]["min_engine_version"]

    product_modules = {
        item["module_name"]: item["version"]
        for item in behavior["dependencies"]
        if "module_name" in item
    }
    export_modules = compat["minecraft_modules"]
    for name, version in product_modules.items():
        assert export_modules.get(name) == version, name

    # stable 模块的 npm 版本与 manifest 模块版本一致；gametest 走 preview
    # 版本号（1.0.0-beta.1.26.20-preview.28），两套体系不同，只比 manifest。
    for name in ("@minecraft/server", "@minecraft/server-ui"):
        assert package["dependencies"].get(name) == product_modules[name], name
