"""内置导出模板的加载、完整性检查与占位符渲染。

模板是仓库资产（``config/templates/addon/``），导出过程只读本地文件，不发起任何
网络请求。``compat.json`` 是导出工具链自己的版本源：``min_engine_version`` 与
``@minecraft/*`` 模块版本都从这里取，不写死产品 addon 的版本；工作区自己的
``package.json`` / ``node_modules`` 声明了版本时优先使用工作区版本。
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from services.agent.export.models import ExportErrorCode

PLACEHOLDER = re.compile(r"\{\{([A-Z0-9_]+)\}\}")

RUNTIME_FILES: tuple[str, ...] = (
    "behavior_packs/manifest.json.tmpl",
    "resource_packs/manifest.json.tmpl",
    "pack_icon.png",
)
DEV_FILES: tuple[str, ...] = (
    "package.json.tmpl",
    "tsconfig.json",
    "just.config.ts",
    "eslint.config.mjs",
    ".prettierrc.json",
    ".env.tmpl",
    ".gitignore",
    "README.md.tmpl",
    "THIRD-PARTY-LICENSES.txt",
    ".vscode/tasks.json",
    ".vscode/launch.json",
    ".vscode/settings.json",
    "pack_icon.png",
    "behavior_packs/manifest.json.tmpl",
    "resource_packs/manifest.json.tmpl",
)

#: 导出包恒有的脚本模块；工作区不 import 也要声明。
BASE_MODULE = "@minecraft/server"

#: 模型没有提供显示描述时的默认文本。
DEFAULT_RUNTIME_DESCRIPTION = "Exported from MCBE AI Agent workspace"
DEFAULT_DEV_DESCRIPTION = (
    "Exported from MCBE AI Agent workspace (development project)"
)

_VERSION_PREFIX = re.compile(r"^[\s^~=<>v]+")
_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


class ExportTemplateError(Exception):
    """模板缺失、占位符无法渲染或版本表不完整。"""

    def __init__(
        self,
        message: str,
        code: ExportErrorCode = ExportErrorCode.TEMPLATE_INCOMPLETE,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def new_uuid() -> str:
    """每次导出新生成一个 v4 uuid，避免与产品 addon 或其他导出包相撞。"""

    return str(uuid4())


def _require_str(value: object, field_path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ExportTemplateError(f"{field_path} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True, slots=True)
class AddonTemplates:
    """一次加载的模板集合：版本表 + 渲染与复制入口。"""

    root: Path
    min_engine_version: tuple[int, int, int]
    minecraft_modules: dict[str, str]

    def path(self, relative: str) -> Path:
        return self.root / relative

    def text(self, relative: str) -> str:
        path = self.path(relative)
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ExportTemplateError(f"无法读取模板 {path}: {exc}") from exc

    def render(self, relative: str, values: Mapping[str, object]) -> str:
        """渲染 ``{{NAME}}`` 占位符；未知占位符或渲染残留都视为模板不完整。"""

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in values:
                raise ExportTemplateError(
                    f"模板 {relative} 的占位符 {{{{{key}}}}} 没有提供值"
                )
            return str(values[key])

        rendered = PLACEHOLDER.sub(replace, self.text(relative))
        if "{{" in rendered:
            raise ExportTemplateError(
                f"模板 {relative} 渲染后仍有未替换的占位符"
            )
        return rendered

    def rendered_json(
        self, relative: str, values: Mapping[str, object]
    ) -> dict[str, object]:
        rendered = self.render(relative, values)
        try:
            parsed = json.loads(rendered)
        except ValueError as exc:
            raise ExportTemplateError(
                f"模板 {relative} 渲染结果不是合法 JSON: {exc}"
            ) from exc
        if not isinstance(parsed, dict):
            raise ExportTemplateError(
                f"模板 {relative} 渲染结果必须是 JSON 对象"
            )
        return parsed

    def copy_asset(self, relative: str, target: Path) -> None:
        source = self.path(relative)
        if not source.is_file():
            raise ExportTemplateError(f"模板文件缺失: {source}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    def dependencies(
        self,
        modules: Iterable[str] = (),
        versions: Mapping[str, str] | None = None,
    ) -> list[dict[str, str]]:
        """按实际 import 的 ``@minecraft/*`` 生成 manifest dependencies。

        ``@minecraft/server`` 恒有；``versions`` 是工作区声明的版本覆盖表，优先于
        ``compat.json``。两者都没有声明版本的模块在导出阶段明确失败，而不是写一个
        加载时才发现错误的包。
        """

        names: list[str] = [BASE_MODULE]
        for name in modules:
            if name not in names:
                names.append(name)
        effective = dict(self.minecraft_modules)
        if versions:
            effective.update(versions)
        missing = [name for name in names if name not in effective]
        if missing:
            raise ExportTemplateError(
                "compat.json 与工作区均未声明以下模块版本："
                + "、".join(missing)
            )
        return [
            {"module_name": name, "version": effective[name]}
            for name in names
        ]


def _normalize_module_version(value: object) -> str | None:
    """去掉 ``^`` / ``~`` / ``>=`` 等前缀；不是合法版本时返回 ``None``。"""

    if not isinstance(value, str):
        return None
    candidate = _VERSION_PREFIX.sub("", value.strip())
    return candidate if _VERSION_PATTERN.fullmatch(candidate) else None


def _installed_version(path: Path) -> str | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    return _normalize_module_version(raw.get("version"))


def workspace_module_versions(
    root: Path | str, *, installed_root: Path | None = None
) -> dict[str, str]:
    """解析工作区声明的 ``@minecraft/*`` 版本，已安装版本优先。

    先读 ``root/package.json`` 的 ``dependencies``，再去掉 ``^`` / ``~`` / ``>=``
    等前缀；随后用 ``root/node_modules/<module>/package.json`` 的 ``version``
    覆盖。无法解析或非法值直接忽略，交给 ``compat.json`` 兜底。
    """

    root_path = Path(root)
    versions: dict[str, str] = {}
    try:
        raw = json.loads(
            (root_path / "package.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        raw = None
    if isinstance(raw, dict):
        dependencies = raw.get("dependencies")
        if isinstance(dependencies, dict):
            for name, value in dependencies.items():
                if not isinstance(name, str) or not name.startswith(
                    "@minecraft/"
                ):
                    continue
                normalized = _normalize_module_version(value)
                if normalized is not None:
                    versions[name] = normalized
    modules = (installed_root or root_path) / "node_modules" / "@minecraft"
    for package in modules.glob("*/package.json"):
        name = f"@minecraft/{package.parent.name}"
        installed = _installed_version(package)
        if installed is not None:
            versions[name] = installed
    return versions


def _min_engine(value: object) -> tuple[int, int, int]:
    if (
        not isinstance(value, list)
        or len(value) != 3
        or not all(type(item) is int and item >= 0 for item in value)
    ):
        raise ExportTemplateError(
            "config/templates/addon/compat.json 的 min_engine_version "
            "必须是三个非负整数"
        )
    return (value[0], value[1], value[2])


def load_templates(root: Path | str) -> AddonTemplates:
    """加载并检查模板目录；缺失任一资产即 ``ExportTemplateError``。"""

    root_path = Path(root)
    if not root_path.is_dir():
        raise ExportTemplateError(f"模板目录不存在: {root_path}")
    compat_path = root_path / "compat.json"
    if not compat_path.is_file():
        raise ExportTemplateError(f"模板版本源缺失: {compat_path}")
    try:
        raw = json.loads(compat_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ExportTemplateError(
            f"模板版本源不是合法 JSON: {compat_path}: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise ExportTemplateError(
            f"模板版本源根节点必须是 JSON 对象: {compat_path}"
        )
    min_engine = _min_engine(raw.get("min_engine_version"))
    modules = raw.get("minecraft_modules")
    if not isinstance(modules, dict):
        raise ExportTemplateError(
            f"模板版本源字段 minecraft_modules 必须是对象: {compat_path}"
        )
    normalized: dict[str, str] = {}
    for name, version in modules.items():
        normalized[_require_str(name, "minecraft_modules key")] = (
            _require_str(version, f"minecraft_modules.{name}")
        )
    if BASE_MODULE not in normalized:
        raise ExportTemplateError(
            f"模板版本源缺少 {BASE_MODULE} 版本: {compat_path}"
        )
    for mode_dir, required in (("runtime", RUNTIME_FILES), ("dev", DEV_FILES)):
        if not (root_path / mode_dir).is_dir():
            raise ExportTemplateError(
                f"模板目录缺少 {mode_dir}/: {root_path}"
            )
        for relative in required:
            path = root_path / mode_dir / relative
            if not path.is_file():
                raise ExportTemplateError(f"模板文件缺失: {path}")
    return AddonTemplates(
        root=root_path,
        min_engine_version=min_engine,
        minecraft_modules=normalized,
    )


def is_v4_uuid(value: str) -> bool:
    try:
        parsed = UUID(value)
    except (TypeError, ValueError):
        return False
    return parsed.version == 4 and str(parsed) == value


__all__ = [
    "BASE_MODULE",
    "DEFAULT_DEV_DESCRIPTION",
    "DEFAULT_RUNTIME_DESCRIPTION",
    "DEV_FILES",
    "RUNTIME_FILES",
    "AddonTemplates",
    "ExportTemplateError",
    "is_v4_uuid",
    "load_templates",
    "new_uuid",
    "workspace_module_versions",
]
