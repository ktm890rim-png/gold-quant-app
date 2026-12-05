#!/usr/bin/env bash
# Run Vite directly so its recorded PID is the actual server, not npm.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/frontend-app"
if ! command -v node >/dev/null 2>&1 || [[ ! -f node_modules/vite/bin/vite.js ]]; then
  printf '缺少 Node.js 或前端依赖，请先在 frontend-app 中运行 npm install。\n' >&2
  exit 1
fi
PORT="${FRONTEND_PORT:-5173}"
if [[ ! "$PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$PORT < 1 || 10#$PORT > 65535 )); then
  printf '无效的 FRONTEND_PORT。\n' >&2
  exit 1
fi
PID_FILE="$ROOT/scripts/.run/frontend.pid"
mkdir -p -- "$(dirname -- "$PID_FILE")"
if [[ -f "$PID_FILE" ]]; then
  read -r PID < "$PID_FILE" || true
  if [[ "${PID:-}" =~ ^[0-9]+$ ]] && kill -0 "$PID" 2>/dev/null; then
    printf '前端 PID 文件指向运行中的进程（%s），请先检查或运行 stop_all.sh。\n' "$PID" >&2
    exit 1
  fi
  rm -f -- "$PID_FILE"
fi
(set -o noclobber; printf '%s\n' "$$" > "$PID_FILE") || exit 1
trap 'rm -f -- "$PID_FILE"' EXIT
printf '启动前端：http://localhost:%s（前台运行）\n' "$PORT"
exec node "$ROOT/frontend-app/node_modules/vite/bin/vite.js" --host 127.0.0.1 --port "$PORT" --strictPort
