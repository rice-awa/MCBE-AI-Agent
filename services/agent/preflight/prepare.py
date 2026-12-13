"""在 Host 监听前准备本地检查器；玩家请求不触发安装。"""

import argparse
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
NODE = "node.exe" if os.name == "nt" else "node"
RECOVERY = "请检查 Node.js、npm 和目录写权限，运行 python services/agent/preflight/prepare.py（已有 npm 缓存可加 --offline）。"


def is_ready() -> bool:
    """用实际入口加载声明和校验标记，不写文件，不依赖全局 Node。"""
    modules = ROOT / "node_modules"
    if not (modules / ".verified").is_file():
        return False
    try:
        subprocess.run(
            [modules / NODE, "--max-old-space-size=384", "checker.cjs"],
            cwd=ROOT, check=True, timeout=15, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if k in ("SystemRoot", "SYSTEMROOT")},
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def install(*, offline: bool = False, verbose: bool = False) -> None:
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        raise FileNotFoundError("准备机需要 Node.js 和 npm。")

    # npm ci 会清空 node_modules。先在同级目录完成安装、声明生成和验证，
    # 保持 generate.cjs 相对仓库的路径不变，失败时不破坏已有安装。
    with TemporaryDirectory(dir=ROOT.parent, prefix=".preflight-") as tmp:
        stage = Path(tmp)
        for source in (ROOT / "package.json", ROOT / "package-lock.json", *ROOT.glob("*.cjs")):
            shutil.copy2(source, stage)
        output = None if verbose else subprocess.DEVNULL
        subprocess.run(
            [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund", "--include=dev",
             "--offline" if offline else "--prefer-offline"],
            cwd=stage, check=True, timeout=60, stdout=output, stderr=output,
        )
        modules = stage / "node_modules"
        private = modules / NODE
        shutil.copy2(node, private)
        for args in (["generate.cjs"], ["checker.cjs", "--verify"]):
            subprocess.run(
                [private, *args], cwd=stage, check=True, timeout=30, stdout=output, stderr=output,
            )
        if not (modules / ".verified").is_file():
            raise OSError("静态检查器未生成验证标记。")
        target = ROOT / "node_modules"
        backup = stage / "previous"
        if target.exists():
            target.rename(backup)
        try:
            modules.rename(target)
        except OSError:
            if backup.exists() and not target.exists():
                backup.rename(target)
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="仅从 npm 缓存安装")
    args = parser.parse_args()
    try:
        install(offline=args.offline, verbose=True)
    except (OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print("本地脚本静态检查已就绪。")


if __name__ == "__main__":
    main()
