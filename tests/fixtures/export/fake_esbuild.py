"""离线测试用的假 esbuild。

由 ``tests/conftest.py`` 拷贝成可执行文件并填上当前解释器的 shebang。
通过环境变量控制行为：

* ``FAKE_ESBUILD_MODE``：``ok``（默认）/ ``fail`` / ``timeout``。
* ``FAKE_ESBUILD_LOG``：每次调用追加一行 JSON（argv 与 mode），用于核对编译次数和参数。

产物是确定性的：``// fake esbuild bundle`` 加上入口源码，足以断言字节相等与
compile hash。它不解析 import，也不联网。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    mode = os.environ.get("FAKE_ESBUILD_MODE", "ok")
    log_path = os.environ.get("FAKE_ESBUILD_LOG")
    if log_path:
        with Path(log_path).open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps({"mode": mode, "argv": sys.argv[1:]}) + "\n"
            )

    entry = Path(sys.argv[1])
    outfile: Path | None = None
    for argument in sys.argv[2:]:
        if argument.startswith("--outfile="):
            outfile = Path(argument.split("=", 1)[1])
        if argument.startswith("--metafile="):
            imports = [
                {"path": module, "external": True}
                for module in ("@minecraft/server", "@minecraft/server-ui", "lodash")
                if f'"{module}"' in entry.read_text()
            ]
            Path(argument.split("=", 1)[1]).write_text(
                json.dumps({"inputs": {str(entry): {"imports": imports}}})
            )

    if mode == "timeout":
        time.sleep(30)
        return 1
    if mode == "fail":
        sys.stderr.write('[ERROR] Expected ";" but found "}"\n')
        sys.stderr.write(f"    {entry}:3:5:\n")
        return 1
    if outfile is None:
        sys.stderr.write("[ERROR] missing --outfile\n")
        return 2

    outfile.write_bytes(b"// fake esbuild bundle\n" + entry.read_bytes())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
