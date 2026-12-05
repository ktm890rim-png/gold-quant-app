#!/usr/bin/env bash
# Foreground local API server; stop from another terminal with stop_all.sh.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/backend"
PYTHON="${PYTHON:-python3}"
if [[ -x "$ROOT/backend/.venv/bin/python" && "$PYTHON" == python3 ]]; then
  PYTHON="$ROOT/backend/.venv/bin/python"
elif [[ -x "$ROOT/.venv/bin/python" && "$PYTHON" == python3 ]]; then
  PYTHON="$ROOT/.venv/bin/python"
fi
if ! "$PYTHON" -c 'import uvicorn' >/dev/null 2>&1; then
  printf '缺少 uvicorn，请先安装 backend/requirements.txt 中的依赖。\n' >&2
  exit 1
fi
PORT="${GOLDQUANT_API_PORT:-8000}"
if [[ ! "$PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$PORT < 1 || 10#$PORT > 65535 )); then
  printf '无效的 GOLDQUANT_API_PORT。\n' >&2
  exit 1
fi
export GOLDQUANT_LIVE="${GOLDQUANT_LIVE:-0}"
export GOLDQUANT_DRY_RUN="${GOLDQUANT_DRY_RUN:-1}"
PID_FILE="$ROOT/scripts/.run/backend.pid"
mkdir -p -- "$(dirname -- "$PID_FILE")"
if [[ -f "$PID_FILE" ]]; then
  read -r PID < "$PID_FILE" || true
  if [[ "${PID:-}" =~ ^[0-9]+$ ]] && kill -0 "$PID" 2>/dev/null; then
    printf '后端 PID 文件指向运行中的进程（%s），请先检查或运行 stop_all.sh。\n' "$PID" >&2
    exit 1
  fi
  rm -f -- "$PID_FILE"
fi
# Noclobber prevents two concurrent launchers from claiming the same PID file.
(set -o noclobber; printf '%s\n' "$$" > "$PID_FILE") || exit 1
trap 'rm -f -- "$PID_FILE"' EXIT
printf '启动后端：http://localhost:%s（前台运行）\n' "$PORT"
exec "$PYTHON" -m uvicorn app.main:app --app-dir "$ROOT/backend" --host 127.0.0.1 --port "$PORT"
