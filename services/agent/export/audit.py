"""导出审计：往 ``agent.dynamic_js.audit_file`` 追加一行 ``kind: "export"``。

与动态 JS 共用同一份审计文件，但只记录路径、体积与编译 hash，不写工作区源码。
审计写入失败由调用方降级为 warning，不改变导出结果。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from uuid import UUID


def append_export_audit(
    path: Path | str,
    *,
    player: str,
    connection_id: UUID,
    mode: str,
    export_id: str,
    ok: bool,
    reason: str | None,
    files: int,
    bytes_used: int,
    compile_hash: str | None,
) -> None:
    """同步追加一行；调用方负责 ``asyncio.to_thread`` 与异常降级。"""

    payload = {
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "kind": "export",
        "player": player,
        "connection_id": str(connection_id),
        "mode": mode,
        "export_id": export_id,
        "ok": ok,
        "reason": reason or None,
        "files": files,
        "bytes": bytes_used,
        "compile_hash": compile_hash or None,
    }
    target = Path(path)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


__all__ = ["append_export_audit"]
