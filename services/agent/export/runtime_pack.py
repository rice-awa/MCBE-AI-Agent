"""纯使用模式产物：可直接放进 ``behavior_packs`` 的独立 addon。

目录结构固定为 ``payload/<pack_name>/{manifest.json,pack_icon.png,scripts/main.js}``。
manifest 由内置模板渲染，每次导出生成两个独立的 v4 uuid（header 与 script module），
``min_engine_version`` 与 ``@minecraft/*`` 版本来自模板目录的 ``compat.json``。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from services.agent.export.models import ExportErrorCode
from services.agent.export.templates import (
    AddonTemplates,
    ExportTemplateError,
    is_v4_uuid,
    new_uuid,
)

PACK_VERSION: tuple[int, int, int] = (1, 0, 0)
_FORMAT_VERSION = 2
_SCRIPT_ENTRY = "scripts/main.js"


def _manifest_error(message: str) -> ExportTemplateError:
    return ExportTemplateError(message, ExportErrorCode.MANIFEST_INVALID)


def _is_int_triplet(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 3
        and all(type(item) is int and item >= 0 for item in value)
    )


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
    module = modules[0]
    if not isinstance(module, dict):
        raise _manifest_error("manifest.modules[0] 必须是对象")
    module_uuid = module.get("uuid")
    if not isinstance(module_uuid, str) or not is_v4_uuid(module_uuid):
        raise _manifest_error("manifest.modules[0].uuid 必须是 v4 uuid")
    if module_uuid == header_uuid:
        raise _manifest_error("manifest 的 header 与 module uuid 必须不同")
    entry = module.get("entry")
    if not isinstance(entry, str) or not entry.strip():
        raise _manifest_error("manifest.modules[0].entry 必须是非空字符串")
    if require_entry and not (pack_root / entry).is_file():
        raise _manifest_error(
            f"manifest.modules[0].entry 指向的文件不存在: {entry}"
        )

    dependencies = manifest.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise _manifest_error("manifest.dependencies 必须是数组")
    seen: set[str] = set()
    for item in dependencies:
        if not isinstance(item, dict):
            raise _manifest_error("manifest.dependencies 的条目必须是对象")
        name = item.get("module_name")
        if not isinstance(name, str) or not name.strip():
            raise _manifest_error("manifest.dependencies 缺少 module_name")
        if name in seen:
            raise _manifest_error(f"manifest.dependencies 重复: {name}")
        seen.add(name)


def _manifest_values(
    templates: AddonTemplates,
    *,
    pack_name: str,
    uuid: str,
    module_uuid: str,
    modules: Iterable[str],
) -> dict[str, object]:
    return {
        "PACK_NAME": pack_name,
        "UUID": uuid,
        "MODULE_UUID": module_uuid,
        "MODULE_NAME": pack_name,
        "VERSION": json.dumps(list(PACK_VERSION)),
        "MIN_ENGINE": json.dumps(list(templates.min_engine_version)),
        "DEPENDENCIES": json.dumps(
            templates.dependencies(modules), ensure_ascii=False
        ),
    }


def build_runtime_payload(
    payload_root: Path,
    templates: AddonTemplates,
    *,
    pack_name: str,
    js: bytes,
    modules: Iterable[str] = (),
    script_eval: bool = False,
    include_pack_icon: bool = True,
) -> str:
    """组装纯使用模式产物，返回 header uuid。"""

    pack_root = payload_root / pack_name
    scripts = pack_root / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "main.js").write_bytes(js)

    header_uuid = new_uuid()
    values = _manifest_values(
        templates,
        pack_name=pack_name,
        uuid=header_uuid,
        module_uuid=new_uuid(),
        modules=modules,
    )
    manifest = templates.rendered_json("runtime/manifest.json.tmpl", values)
    if script_eval:
        manifest["capabilities"] = ["script_eval"]
    (pack_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if include_pack_icon:
        templates.copy_asset("runtime/pack_icon.png", pack_root / "pack_icon.png")
    validate_pack_manifest(manifest, pack_root)
    return header_uuid


__all__ = ["PACK_VERSION", "build_runtime_payload", "validate_pack_manifest"]
