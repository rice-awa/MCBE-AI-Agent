#!/usr/bin/env bash
# MCBE AI Agent 启动脚本：自动准备虚拟环境 + 同步依赖 + 启动 Host/Agent
# 用法：
#   ./start.sh                 # 读取 config.json，并启动审计面板 127.0.0.1:8765
#   ./start.sh --port 25566    # 传 CLI 参数（会覆盖配置文件）
#   ./start.sh --audit-port 9000
#   LOG_LEVEL=DEBUG ./start.sh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

VENV_DIR="${VENV_DIR:-$PROJECT_DIR/.venv}"
PY_BIN="$VENV_DIR/bin/python"
REQ_FILE="$PROJECT_DIR/requirements.txt"
LOG_LEVEL="${LOG_LEVEL:-INFO}"
PIP_INDEX="${PIP_INDEX:-https://pypi.tuna.tsinghua.edu.cn/simple}"

log() { printf '[start] %s\n' "$*"; }

# --- 1. 虚拟环境 ---
fresh=0
if [ ! -x "$PY_BIN" ]; then
  fresh=1
  log "未找到虚拟环境，开始创建：$VENV_DIR"
  if command -v uv >/dev/null 2>&1; then
    uv venv --python 3.12 "$VENV_DIR"
  else
    SYS_PY="$(command -v python3.12 || command -v python3.11 || command -v python3)"
    "$SYS_PY" -c 'import sys; assert sys.version_info >= (3,11), "需要 Python 3.11+"'
    "$SYS_PY" -m venv "$VENV_DIR"
  fi
  log "虚拟环境已创建：$("$PY_BIN" -V 2>&1)"
else
  log "复用虚拟环境：$("$PY_BIN" -V 2>&1) ($VENV_DIR)"
fi

# --- 2. 依赖同步（requirements.txt 变了才装） ---
STAMP="$VENV_DIR/.requirements.sha256"
WANT_HASH="$("$PY_BIN" -c 'import hashlib; print(hashlib.file_digest(open("requirements.txt", "rb"), "sha256").hexdigest())')"
if [ "$fresh" = 1 ] || [ ! -f "$STAMP" ] || [ "$(cat "$STAMP" 2>/dev/null || true)" != "$WANT_HASH" ]; then
  log "同步依赖中"
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PY_BIN" -r "$REQ_FILE" -i "$PIP_INDEX"
  else
    "$PY_BIN" -m pip install -r "$REQ_FILE" -i "$PIP_INDEX"
  fi
  printf '%s' "$WANT_HASH" > "$STAMP"
  log "依赖同步完成"
else
  log "依赖已是最新，跳过安装"
fi

# 监听地址和端口由 serve 从 config.json 读取，显式传参可临时覆盖。
"$PY_BIN" -m config.initialization
exec "$PY_BIN" cli.py serve --log-level "$LOG_LEVEL" --audit "$@"
