#!/usr/bin/env bash
# MCBE AI Agent 启动脚本：自动准备虚拟环境 + 同步依赖 + 启动 Host/Agent
# 用法：
#   ./start.sh                 # 默认 0.0.0.0:18080，并启动审计面板 127.0.0.1:8765
#   ./start.sh --port 25566    # 传 CLI 参数（会覆盖脚本默认值）
#   ./start.sh --audit-port 9000
#   PORT=25566 ./start.sh      # 用环境变量改端口
#   LOG_LEVEL=DEBUG ./start.sh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

VENV_DIR="${VENV_DIR:-$PROJECT_DIR/.venv}"
PY_BIN="$VENV_DIR/bin/python"
REQ_FILE="$PROJECT_DIR/requirements.txt"
HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-18080}"
LOG_LEVEL="${LOG_LEVEL:-INFO}"
PIP_INDEX="${PIP_INDEX:-https://pypi.tuna.tsinghua.edu.cn/simple}"

log() { printf '[start] %s\n' "$*"; }

# --- 1. 虚拟环境 ---
if [ ! -x "$PY_BIN" ]; then
  log "未找到虚拟环境，开始创建：$VENV_DIR"
  if command -v uv >/dev/null 2>&1; then
    uv python install 3.12 >/dev/null 2>&1 || true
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
WANT_HASH="$(sha256sum "$REQ_FILE" | awk '{print $1}')"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP" 2>/dev/null || true)" != "$WANT_HASH" ]; then
  log "同步依赖中（pip，镜像：$PIP_INDEX）"
  "$PY_BIN" -m pip install --upgrade pip -i "$PIP_INDEX" >/dev/null
  "$PY_BIN" -m pip install -r "$REQ_FILE" -i "$PIP_INDEX"
  printf '%s' "$WANT_HASH" > "$STAMP"
  log "依赖同步完成"
else
  log "依赖已是最新，跳过安装"
fi

# --- 3. 配置文件检查 ---
[ -f "$PROJECT_DIR/config.json" ] || log "警告：没有 config.json，先跑一次 .venv/bin/python cli.py init"
if [ -f "$PROJECT_DIR/.env" ] && grep -q 'sk-test-placeholder' "$PROJECT_DIR/.env" 2>/dev/null; then
  log "提醒：.env 里还是占位 key（sk-test-placeholder），真实 provider 调用会失败"
fi

# --- 4. 端口占用预检 ---
if command -v ss >/dev/null 2>&1 && ss -lnt 2>/dev/null | grep -qE "[:.]${PORT}\b"; then
  log "错误：端口 $PORT 已被占用，换一个：PORT=xxxx ./start.sh"
  exit 1
fi

# --- 5. 启动 ---
log "启动：host=$HOST port=$PORT log_level=$LOG_LEVEL"
exec "$PY_BIN" cli.py serve --host "$HOST" --port "$PORT" --log-level "$LOG_LEVEL" --audit "$@"
