"""开发模式产物：可继续本地开发的 ts-starter 工程。

不拉取任何在线模板：``package.json``、``tsconfig.json``、``esbuild.config.mjs``
与双包骨架全部来自仓库内的 ``config/templates/addon/dev/``。工作区源文件按入口
所在目录的相对路径拷进 ``scripts/``，入口文件固定改名为 ``scripts/main.ts``，
相对 import 因此在导出工程里仍然成立。

``behavior_packs/<pack_name>/`` 与 ``resource_packs/<pack_name>/`` 的 manifest
互相声明依赖，导入后两包一起生效；两者都使用与纯使用模式相同的 PACK_VERSION。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from services.agent.export.compiler import standalone_scheduler
from services.agent.export.models import ExportErrorCode
from services.agent.export.runtime_pack import (
    BEHAVIOR_DIR,
    RESOURCE_DIR,
    build_pack_pair,
)
from services.agent.export.templates import (
    DEFAULT_DEV_DESCRIPTION,
    AddonTemplates,
    ExportTemplateError,
)

SCRIPT_ENTRY = "scripts/main.ts"
_REQUIRED_DEV_DEPENDENCIES = (
    "@minecraft/core-build-tasks",
    "just-scripts",
    "typescript",
)


def _project_error(message: str) -> ExportTemplateError:
    return ExportTemplateError(message, ExportErrorCode.MANIFEST_INVALID)


def _package_name(pack_name: str) -> str:
    normalized = "".join(
        char.lower() if char.isalnum() else "-" for char in pack_name
    ).strip("-")
    return normalized or "mcbe-ai-export"


def _copy_sources(
    project_root: Path,
    *,
    source_root: Path,
    source_files: Sequence[Path],
) -> None:
    """把工作区源码树原样放入 ``scripts/``，确保相对 import 保持有效。"""

    scripts = project_root / "scripts"
    scripts.mkdir(parents=True)
    for path in sorted(
        source_files, key=lambda item: item.relative_to(source_root).as_posix()
    ):
        target = scripts / path.relative_to(source_root)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _validate_package_json(package: Mapping[str, object]) -> None:
    scripts = package.get("scripts")
    if not isinstance(scripts, dict) or not isinstance(
        scripts.get("build"), str
    ):
        raise _project_error("package.json 缺少 scripts.build")
    dev_dependencies = package.get("devDependencies")
    if not isinstance(dev_dependencies, dict):
        raise _project_error("package.json 缺少 devDependencies")
    missing = [
        name for name in _REQUIRED_DEV_DEPENDENCIES
        if name not in dev_dependencies
    ]
    if missing:
        raise _project_error(
            "package.json 缺少 devDependencies: " + "、".join(missing)
        )
    if not isinstance(package.get("dependencies"), dict):
        raise _project_error("package.json 缺少 dependencies")


def _validate_tsconfig(config: Mapping[str, object]) -> None:
    compiler_options = config.get("compilerOptions")
    if not isinstance(compiler_options, dict):
        raise _project_error("tsconfig.json 缺少 compilerOptions")
    include = config.get("include")
    if not isinstance(include, list) or not include:
        raise _project_error("tsconfig.json 缺少 include")


def build_dev_project(
    payload_root: Path,
    templates: AddonTemplates,
    *,
    pack_name: str,
    source_root: Path,
    entry_rel: str,
    source_files: Sequence[Path],
    modules: Iterable[str] = (),
    include_pack_icon: bool = True,
    display_name: str | None = None,
    description: str | None = None,
    versions: Mapping[str, str] | None = None,
) -> str:
    """组装开发模式工程，返回 behavior pack 的 header uuid。

    ``display_name`` / ``description`` 只影响双包 manifest 的展示字段；
    ``versions`` 是工作区声明的模块版本覆盖表，同时用于 manifest 与
    ``package.json`` 的 dependencies。
    """

    project_root = payload_root / pack_name
    _copy_sources(
        project_root,
        source_root=source_root,
        source_files=source_files,
    )
    entry_path = project_root / "scripts" / entry_rel
    if not entry_path.is_file():
        raise _project_error(f"开发工程缺少入口 {entry_path.relative_to(project_root)}")

    dependencies = {
        item["module_name"]: item["version"]
        for item in templates.dependencies(modules, versions)
    }
    package_name = _package_name(pack_name)
    package_values = {
        "PACKAGE_NAME": package_name,
        "PACK_NAME": pack_name,
        "MINECRAFT_DEPENDENCIES": json.dumps(
            dependencies, ensure_ascii=False
        ),
    }
    package = templates.rendered_json("dev/package.json.tmpl", package_values)
    _validate_package_json(package)
    ui = "@minecraft/server-ui"
    if ui not in dependencies and any(
        ui.encode() in path.read_bytes() for path in source_files if path.suffix != ".json"
    ):
        for item in templates.dependencies((ui,), versions):
            if item["module_name"] == ui:
                dev_dependencies = package["devDependencies"]
                assert isinstance(dev_dependencies, dict)
                dev_dependencies[ui] = item["version"]
    _write_json(project_root / "package.json", package)
    (project_root / ".env").write_text(
        templates.render("dev/.env.tmpl", package_values), encoding="utf-8"
    )
    (project_root / "tsconfig.json").write_text(
        templates.text("dev/tsconfig.json"), encoding="utf-8"
    )
    try:
        tsconfig = json.loads(
            (project_root / "tsconfig.json").read_text(encoding="utf-8")
        )
    except ValueError as exc:
        raise _project_error(f"tsconfig.json 不是合法 JSON: {exc}") from exc
    if not isinstance(tsconfig, dict):
        raise _project_error("tsconfig.json 根节点必须是对象")
    _validate_tsconfig(tsconfig)
    tsconfig["include"] = [f"scripts/{entry_rel}", "scripts/**/*.d.ts"]
    tsconfig["compilerOptions"].update(
        allowJs=True, resolveJsonModule=True, allowImportingTsExtensions=True, jsx="preserve"
    )
    _write_json(project_root / "tsconfig.json", tsconfig)
    if any(b"@minecraft/agent" in path.read_bytes() for path in source_files):
        (project_root / "agent.ts").write_text(standalone_scheduler(), encoding="utf-8")
        tsconfig["compilerOptions"].setdefault("paths", {})["@minecraft/agent"] = [
            "./agent.ts"
        ]
        _write_json(project_root / "tsconfig.json", tsconfig)
    (project_root / "just.config.ts").write_text(
        templates.render(
            "dev/just.config.ts",
            {
                "PACK_NAME": pack_name,
                "ENTRY_PATH": f"./scripts/{Path(entry_rel).as_posix()}",
            },
        ),
        encoding="utf-8",
    )
    for relative in (
        "dev/eslint.config.mjs",
        "dev/.prettierrc.json",
        "dev/README.md.tmpl",
    ):
        rendered = templates.render(
            relative,
            {
                "PACK_NAME": pack_name,
                "PACKAGE_NAME": package_name,
                "ENTRY_PATH": f"scripts/{Path(entry_rel).as_posix()}",
            },
        )
        target_name = Path(relative).name.removesuffix(".tmpl")
        (project_root / target_name).write_text(rendered, encoding="utf-8")
    templates.copy_asset("dev/.gitignore", project_root / ".gitignore")
    templates.copy_asset(
        "dev/THIRD-PARTY-LICENSES.txt",
        project_root / "THIRD-PARTY-LICENSES.txt",
    )
    for relative in (
        "dev/.vscode/tasks.json",
        "dev/.vscode/launch.json",
        "dev/.vscode/settings.json",
    ):
        templates.copy_asset(relative, project_root / relative.removeprefix("dev/"))

    behavior_uuid = build_pack_pair(
        project_root,
        templates,
        pack_name=pack_name,
        display_name=display_name or pack_name,
        description=description or DEFAULT_DEV_DESCRIPTION,
        modules=modules,
        versions=versions,
        behavior_files="dev/behavior_packs",
        resource_template="dev/resource_packs/manifest.json.tmpl",
        script_eval=False,
        # scripts/main.js 由用户本地构建产出，此刻还不存在。
        require_entry=False,
    )
    if include_pack_icon:
        for icon in (
            Path(BEHAVIOR_DIR) / pack_name / "pack_icon.png",
            Path(RESOURCE_DIR) / pack_name / "pack_icon.png",
        ):
            templates.copy_asset("dev/pack_icon.png", project_root / icon)
    return behavior_uuid


__all__ = ["SCRIPT_ENTRY", "build_dev_project"]
