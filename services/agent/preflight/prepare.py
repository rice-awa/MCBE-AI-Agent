"""准备可移植的本机检查器；运行 Host 时绝不触发安装。"""

import argparse
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline', action='store_true', help='仅从 npm 缓存安装；缺包时用联网准备机 npm ci 后复制同平台目录')
    args = parser.parse_args()
    node, npm = shutil.which('node'), shutil.which('npm')
    if not node or not npm:
        parser.error('准备机需要 Node.js 和 npm；离线目标机可直接复制同平台准备好的 preflight 目录。')
    subprocess.run(
        [npm, 'ci', '--ignore-scripts', '--no-audit', '--no-fund', '--include=dev',
         *(['--offline'] if args.offline else [])], cwd=ROOT, check=True,
    )
    if args.offline:
        print('离线安装已从本机 npm 缓存完成；缓存缺失时请在联网机器运行 npm ci --ignore-scripts，再复制 services/agent/preflight/node_modules。')
    private = ROOT / 'node_modules' / ('node.exe' if os.name == 'nt' else 'node')
    shutil.copy2(node, private)
    subprocess.run([private, 'generate.cjs'], cwd=ROOT, check=True)
    subprocess.run([private, 'checker.cjs', '--verify'], cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
