"""导出结果模型、错误码与落盘元数据。

导出是 Host 侧本地文件业务：结果结构面向模型（``ExportOutcome.as_tool_result``），
落盘结构（``ExportMeta``）面向后续排查。两者都只包含路径、体积与编译 hash，
不包含工作区源码正文。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ExportMode(StrEnum):
    """导出模式。"""

    RUNTIME = "runtime"
    DEV = "dev"


class ExportStatus(StrEnum):
    """一次导出请求的终态。"""

    EXPORTED = "exported"
    FAILED = "failed"
    REJECTED = "rejected"
    DISABLED = "disabled"


class ExportErrorCode(StrEnum):
    """稳定的失败原因码，放在结果的 ``reason`` 字段里。"""

    DISABLED = "DISABLED"
    NOT_ADMIN = "NOT_ADMIN"
    INVALID_PARAMS = "INVALID_PARAMS"
    FILE_CHANGED = "FILE_CHANGED"
    ESBUILD_MISSING = "ESBUILD_MISSING"
    THIRD_PARTY_IMPORT = "THIRD_PARTY_IMPORT"
    COMPILE_FAILED = "COMPILE_FAILED"
    COMPILE_TIMEOUT = "COMPILE_TIMEOUT"
    TEMPLATE_INCOMPLETE = "TEMPLATE_INCOMPLETE"
    MANIFEST_INVALID = "MANIFEST_INVALID"
    DEST_EXISTS = "DEST_EXISTS"
    SIZE_EXCEEDED = "SIZE_EXCEEDED"
    DISK_FULL = "DISK_FULL"
    IO_ERROR = "IO_ERROR"


@dataclass(frozen=True, slots=True)
class CompileDiagnostic:
    """esbuild 的一条结构化诊断；``file`` 是相对工作区的路径。"""

    file: str
    line: int | None
    column: int | None
    message: str

    def as_dict(self) -> dict[str, object]:
        return {
            "file": self.file,
            "line": self.line,
            "column": self.column,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class CompileArtifact:
    """一次成功的编译产物。

    ``js`` 只在导出过程内使用，不进入工具结果；``compile_hash`` 是产物字节的
    SHA-256 十六进制摘要前 16 位。
    """

    js: bytes
    compile_hash: str
    byte_count: int
    modules: tuple[str, ...] = ()
    inputs: tuple[str, ...] = ()
    edges: tuple[tuple[str, str, str], ...] = ()


class ExportCompileMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "unavailable"]
    hash: str | None = None
    bytes: int = Field(default=0, ge=0)


class ExportSourceMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry: str
    workspace: str


class ExportMeta(BaseModel):
    """``<export_dir>/export_meta.json`` 的形状。"""

    model_config = ConfigDict(extra="forbid")

    export_id: str
    mode: ExportMode
    pack_name: str
    uuid: str
    compile_hash: str | None = None
    compile: ExportCompileMeta
    file_count: int = Field(ge=0)
    bytes: int = Field(ge=0)
    source: ExportSourceMeta
    created_at: str
    player: str

    def dumps(self) -> str:
        return self.model_dump_json(indent=2, exclude_none=False)


@dataclass(frozen=True, slots=True)
class ExportOutcome:
    """一次导出的结构化结果；工具层原样交给模型。"""

    status: ExportStatus
    reason: ExportErrorCode | None = None
    message: str = ""
    mode: str = ""
    export_dir: str = ""
    export_id: str = ""
    file_count: int = 0
    bytes: int = 0
    compile_hash: str | None = None
    warnings: tuple[str, ...] = ()
    diagnostics: tuple[CompileDiagnostic, ...] = ()
    mcaddon_path: str | None = None
    path: str = ""
    entry: str = ""
    source_published: bool = False

    @property
    def ok(self) -> bool:
        return self.status is ExportStatus.EXPORTED

    def as_tool_result(self) -> dict[str, object]:
        if self.reason is ExportErrorCode.FILE_CHANGED:
            return {"ok": False, "reason": self.reason.value, "path": self.path}
        result: dict[str, object] = {
            "ok": self.ok,
            "status": self.status.value,
            "reason": self.reason.value if self.reason is not None else "",
            "message": self.message,
            "mode": self.mode,
            "export_dir": self.export_dir,
            "file_count": self.file_count,
            "bytes": self.bytes,
            "compile_hash": self.compile_hash,
            "warnings": list(self.warnings),
        }
        if self.entry:
            result["entry"] = self.entry
            result["source_published"] = self.source_published
        if self.mcaddon_path:
            result["mcaddon_path"] = self.mcaddon_path
        if self.diagnostics:
            result["diagnostics"] = [
                item.as_dict() for item in self.diagnostics
            ]
        return result

    @classmethod
    def rejected(
        cls,
        reason: ExportErrorCode,
        message: str,
        *,
        mode: str = "",
    ) -> ExportOutcome:
        return cls(
            status=ExportStatus.REJECTED,
            reason=reason,
            message=message,
            mode=mode,
        )

    @classmethod
    def failed(
        cls,
        reason: ExportErrorCode,
        message: str,
        *,
        mode: str = "",
        warnings: tuple[str, ...] = (),
        diagnostics: tuple[CompileDiagnostic, ...] = (),
    ) -> ExportOutcome:
        return cls(
            status=ExportStatus.FAILED,
            reason=reason,
            message=message,
            mode=mode,
            warnings=warnings,
            diagnostics=diagnostics,
        )


__all__ = [
    "CompileArtifact",
    "CompileDiagnostic",
    "ExportCompileMeta",
    "ExportErrorCode",
    "ExportMeta",
    "ExportMode",
    "ExportOutcome",
    "ExportSourceMeta",
    "ExportStatus",
]
