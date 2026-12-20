"""纯使用模式产物：``payload/`` 下的行为包、资源包和可导入的 ``.mcaddon``。

行为包声明脚本模块依赖与
资源包依赖，资源包反向声明行为包依赖，两个包互为依赖，导入后一起生效。
manifest 由内置模板渲染，每次导出生成四个独立 v4 uuid（BP header / BP 模块 /
RP header / RP 模块），``min_engine_version`` 来自模板目录的 ``compat.json``；
``@minecraft/*`` 版本优先取工作区声明（``package.json`` / ``node_modules``），
否则回落到 ``compat.json``。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from services.agent.export.models import ExportErrorCode
from services.agent.export.templates import (
    DEFAULT_RUNTIME_DESCRIPTION,
    AddonTemplates,
    ExportTemplateError,
    is_v4_uuid,
    new_uuid,
)

PACK_VERSION: tuple[int, int, int] = (1, 0, 0)
_FORMAT_VERSION = 2
SCRIPT_ENTRY = "scripts/main.js"

BEHAVIOR_DIR = "behavior_packs"
RESOURCE_DIR = "resource_packs"


def _manifest_error(message: str) -> ExportTemplateError:
    return ExportTemplateError(message, ExportErrorCode.MANIFEST_INVALID)


def _is_int_triplet(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 3
        and all(type(item) is int and item >= 0 for item in value)
    )


def pack_dependency(uuid: str) -> dict[str, object]:
    """跨包依赖条目：``uuid`` 指向另一个包的 ``header.uuid``。"""

    return {"uuid": uuid, "version": list(PACK_VERSION)}


def validate_pack_manifest(
    manifest: Mapping[str, object],
    pack_root: Path,
    *,
    require_entry: bool = True,
) -> None:
    """校验渲染后的 manifest；失败抛 ``MANIFEST_INVALID``。

    ``require_entry`` 为真时要求 script module 的 ``entry`` 在包目录里真实存在；
    开发模式的包要等用户本地构建后才会有 ``scripts/main.js``，因此传 ``False``。
    """

    if manifest.get("format_version") != _FORMAT_VERSION:
        raise _manifest_error(
            f"manifest.format_version 必须是 {_FORMAT_VERSION}"
        )
    header = manifest.get("header")
    if not isinstance(header, dict):
        raise _manifest_error("manifest.header 必须是对象")
    header_uuid = header.get("uuid")
    if not isinstance(header_uuid, str) or not is_v4_uuid(header_uuid):
        raise _manifest_error("manifest.header.uuid 必须是 v4 uuid")
    if not _is_int_triplet(header.get("version")):
        raise _manifest_error("manifest.header.version 必须是三个非负整数")
    if not _is_int_triplet(header.get("min_engine_version")):
        raise _manifest_error(
            "manifest.header.min_engine_version 必须是三个非负整数"
        )

    modules = manifest.get("modules")
    if not isinstance(modules, list) or not modules:
        raise _manifest_error("manifest.modules 必须是非空数组")
    for module in modules:
        if not isinstance(module, dict):
            raise _manifest_error("manifest.modules 的条目必须是对象")
        module_uuid = module.get("uuid")
        if not isinstance(module_uuid, str) or not is_v4_uuid(module_uuid):
            raise _manifest_error("manifest.modules[].uuid 必须是 v4 uuid")
        if module_uuid == header_uuid:
            raise _manifest_error("manifest 的 header 与 module uuid 必须不同")
        if not _is_int_triplet(module.get("version")):
            raise _manifest_error(
                "manifest.modules[].version 必须是三个非负整数"
            )
        if module.get("type") == "script":
            entry = module.get("entry")
            if not isinstance(entry, str) or not entry.strip():
                raise _manifest_error(
                    "manifest.modules[].entry 必须是非空字符串"
                )
            if require_entry and not (pack_root / entry).is_file():
                raise _manifest_error(
                    f"manifest.modules[].entry 指向的文件不存在: {entry}"
                )

    dependencies = manifest.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise _manifest_error("manifest.dependencies 必须是数组")
    seen: set[str] = set()
    for item in dependencies:
        if not isinstance(item, dict):
            raise _manifest_error("manifest.dependencies 的条目必须是对象")
        name = item.get("module_name")
        uuid = item.get("uuid")
        if name is None and uuid is None:
            raise _manifest_error(
                "manifest.dependencies 条目必须有 module_name 或 uuid"
            )
        key = str(name if name is not None else uuid)
        if key in seen:
            raise _manifest_error(f"manifest.dependencies 重复: {key}")
        seen.add(key)


def validate_linked_packs(
    behavior_manifest: Mapping[str, object],
    resource_manifest: Mapping[str, object],
) -> None:
    """校验行为包与资源包互相声明依赖，且 uuid/版本对得上。"""

    behavior_header = behavior_manifest.get("header")
    resource_header = resource_manifest.get("header")
    if not isinstance(behavior_header, dict) or not isinstance(
        resource_header, dict
    ):
        raise _manifest_error("manifest.header 必须是对象")
    behavior_uuid = behavior_header.get("uuid")
    resource_uuid = resource_header.get("uuid")
    behavior_deps = behavior_manifest.get("dependencies")
    resource_deps = resource_manifest.get("dependencies")
    if not isinstance(behavior_deps, list) or not isinstance(
        resource_deps, list
    ):
        raise _manifest_error("manifest.dependencies 必须是数组")

    def _links(deps: list[object], expected: object) -> bool:
        return any(
            isinstance(item, dict) and item.get("uuid") == expected
            for item in deps
        )

    if not _links(resource_deps, behavior_uuid):
        raise _manifest_error("资源包未声明对行为包的依赖")
    if not _links(behavior_deps, resource_uuid):
        raise _manifest_error("行为包未声明对资源包的依赖")


def _manifest_values(
    templates: AddonTemplates,
    *,
    pack_name: str,
    display_name: str,
    description: str,
    uuid: str,
    module_uuid: str,
    modules: Iterable[str],
    versions: Mapping[str, str] | None,
    pack_dependencies: Iterable[dict[str, object]] = (),
) -> dict[str, object]:
    dependencies: list[Mapping[str, object]] = list(templates.dependencies(modules, versions))
    dependencies.extend(pack_dependencies)
    return {
        "PACK_NAME": pack_name,
        "PACK_TITLE": display_name,
        "PACK_DESCRIPTION": description,
        "UUID": uuid,
        "MODULE_UUID": module_uuid,
        "MODULE_NAME": pack_name,
        "VERSION": json.dumps(list(PACK_VERSION)),
        "MIN_ENGINE": json.dumps(list(templates.min_engine_version)),
        "DEPENDENCIES": json.dumps(dependencies, ensure_ascii=False),
    }


def build_behavior_pack(
    pack_root: Path,
    templates: AddonTemplates,
    *,
    pack_name: str,
    display_name: str,
    description: str,
    modules: Iterable[str],
    versions: Mapping[str, str] | None,
    resource_uuid: str,
    uuid: str | None = None,
    module_uuid: str | None = None,
    template: str = "behavior_packs/manifest.json.tmpl",
    require_entry: bool = True,
    script_eval: bool = False,
) -> str:
    """渲染行为包 manifest，返回 header uuid。"""

    header_uuid = uuid or new_uuid()
    values = _manifest_values(
        templates,
        pack_name=pack_name,
        display_name=display_name,
        description=description,
        uuid=header_uuid,
        module_uuid=module_uuid or new_uuid(),
        modules=modules,
        versions=versions,
        pack_dependencies=(pack_dependency(resource_uuid),),
    )
    manifest = templates.rendered_json(template, values)
    if script_eval:
        manifest["capabilities"] = ["script_eval"]
    (pack_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    validate_pack_manifest(manifest, pack_root, require_entry=require_entry)
    return header_uuid


def build_resource_pack(
    pack_root: Path,
    templates: AddonTemplates,
    *,
    pack_name: str,
    display_name: str,
    description: str,
    behavior_uuid: str,
    uuid: str | None = None,
    module_uuid: str | None = None,
    template: str = "resource_packs/manifest.json.tmpl",
) -> str:
    """渲染资源包 manifest，返回 header uuid。"""

    header_uuid = uuid or new_uuid()
    values = {
        "PACK_NAME": pack_name,
        "PACK_TITLE": display_name,
        "PACK_DESCRIPTION": description,
        "MODULE_NAME": pack_name,
        "VERSION": json.dumps(list(PACK_VERSION)),
        "MIN_ENGINE": json.dumps(list(templates.min_engine_version)),
        "RESOURCE_UUID": header_uuid,
        "RESOURCE_MODULE_UUID": module_uuid or new_uuid(),
        "PACK_UUID": behavior_uuid,
    }
    manifest = templates.rendered_json(template, values)
    (pack_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    validate_pack_manifest(manifest, pack_root, require_entry=False)
    return header_uuid


def build_pack_pair(
    payload_root: Path,
    templates: AddonTemplates,
    *,
    pack_name: str,
    display_name: str,
    description: str,
    modules: Iterable[str],
    versions: Mapping[str, str] | None,
    behavior_files: str,
    resource_template: str,
    script_eval: bool = False,
    require_entry: bool = True,
) -> str:
    """组装 BP+RP 双包骨架，返回行为包 header uuid。

    ``behavior_files`` / ``resource_template`` 是相对模板目录的路径前缀；
    调用方在骨架之外负责填充各自的内容。
    """

    behavior_root = payload_root / BEHAVIOR_DIR / pack_name
    resource_root = payload_root / RESOURCE_DIR / pack_name
    behavior_root.mkdir(parents=True, exist_ok=True)
    resource_root.mkdir(parents=True, exist_ok=True)

    resource_uuid = new_uuid()
    behavior_uuid = build_behavior_pack(
        behavior_root,
        templates,
        pack_name=pack_name,
        display_name=display_name,
        description=description,
        modules=modules,
        versions=versions,
        resource_uuid=resource_uuid,
        template=f"{behavior_files}/manifest.json.tmpl",
        require_entry=require_entry,
        script_eval=script_eval,
    )
    build_resource_pack(
        resource_root,
        templates,
        pack_name=pack_name,
        display_name=display_name,
        description=description,
        behavior_uuid=behavior_uuid,
        uuid=resource_uuid,
        template=resource_template,
    )
    validate_linked_packs(
        json.loads(
            (behavior_root / "manifest.json").read_text(encoding="utf-8")
        ),
        json.loads(
            (resource_root / "manifest.json").read_text(encoding="utf-8")
        ),
    )
    return behavior_uuid


def archive_runtime_packs(payload_root: Path, pack_name: str) -> Path:
    """直接将已生成的双包写入归档，两个 mcpack 内的 manifest 均位于根目录。"""
    target = payload_root / f"{pack_name}.mcaddon"
    with ZipFile(target, "x") as addon:
        for directory, suffix in ((BEHAVIOR_DIR, "bp"), (RESOURCE_DIR, "rp")):
            root = payload_root / directory / pack_name
            with (
                addon.open(f"{pack_name}_{suffix}.mcpack", "w") as stream,
                ZipFile(stream, "w", compression=ZIP_DEFLATED) as pack,
            ):
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        pack.write(path, path.relative_to(root).as_posix())
    return target


def build_runtime_payload(
    payload_root: Path,
    templates: AddonTemplates,
    *,
    pack_name: str,
    js: bytes,
    modules: Iterable[str] = (),
    script_eval: bool = False,
    include_pack_icon: bool = True,
    display_name: str | None = None,
    description: str | None = None,
    versions: Mapping[str, str] | None = None,
) -> str:
    """组装纯使用模式产物，返回行为包 header uuid。

    ``display_name`` / ``description`` 只影响 manifest 的展示字段；目录名与
    模块名仍用 ``pack_name``。``versions`` 是工作区声明的模块版本覆盖表。
    """

    title = display_name or pack_name
    text = description or DEFAULT_RUNTIME_DESCRIPTION
    behavior_uuid = build_pack_pair(
        payload_root,
        templates,
        pack_name=pack_name,
        display_name=title,
        description=text,
        modules=modules,
        versions=versions,
        behavior_files="runtime/behavior_packs",
        resource_template="runtime/resource_packs/manifest.json.tmpl",
        script_eval=script_eval,
        # main.js 在骨架之后才写入，entry 存在性由下面的二次校验负责。
        require_entry=False,
    )
    behavior_root = payload_root / BEHAVIOR_DIR / pack_name
    scripts = behavior_root / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "main.js").write_bytes(js)
    # 脚本落盘后重跑一次校验，确保模板声明的 entry 真实存在。
    validate_pack_manifest(
        json.loads(
            (behavior_root / "manifest.json").read_text(encoding="utf-8")
        ),
        behavior_root,
        require_entry=True,
    )
    if include_pack_icon:
        templates.copy_asset(
            "runtime/pack_icon.png", behavior_root / "pack_icon.png"
        )
        templates.copy_asset(
            "runtime/pack_icon.png",
            payload_root / RESOURCE_DIR / pack_name / "pack_icon.png",
        )
    return behavior_uuid


__all__ = [
    "BEHAVIOR_DIR",
    "PACK_VERSION",
    "RESOURCE_DIR",
    "archive_runtime_packs",
    "build_behavior_pack",
    "build_pack_pair",
    "build_resource_pack",
    "build_runtime_payload",
    "pack_dependency",
    "validate_linked_packs",
    "validate_pack_manifest",
]
