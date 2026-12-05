"""本地审计平台入口。

只展示 Host 进程写入的真实 Agent trace，不生成示例数据::

    python cli.py serve                                   # 默认写 data/audit.sqlite3
    python tools/audit_viewer.py                          # 读取同一路径，实时刷新

如果 ``config.json`` 的 ``logfire.audit_db`` 指向其它路径，用 ``--db`` 保持一致。
查看器只监听本机、不占用产品端口 8080，也不需要 ``LOGFIRE_TOKEN``。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
import threading
from pathlib import Path

# 直接以 ``python tools/audit_viewer.py`` 运行时，仓库根目录不在 sys.path。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.audit.server import create_server
from tools.audit.store import DEFAULT_DB_PATH, AuditStore


async def main(args: argparse.Namespace) -> None:
    store = AuditStore(args.db)
    server = create_server(store, host=args.host, port=args.port)
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    print(f"审计平台: http://{host}:{port}", flush=True)
    print(f"数据库:   {Path(store.path).resolve()}", flush=True)
    print(
        "等待真实请求：保持 `python cli.py serve` 运行，聊天后列表会自动刷新。",
        flush=True,
    )
    print("按 Ctrl+C 停止。", flush=True)

    try:
        await asyncio.Event().wait()
    finally:
        server.shutdown()
        server.server_close()
        store.close()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MCBE AI Agent 本地审计平台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址")
    parser.add_argument("--port", type=int, default=8765, help="监听端口")
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite 数据库路径"
    )
    return parser.parse_args()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main(_parse_args()))
