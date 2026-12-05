#!/usr/bin/env bash
# Stop only servers recorded by these launchers, never broad process matches.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
RESULT=0
for SERVICE in backend frontend; do
  PID_FILE="$ROOT/scripts/.run/$SERVICE.pid"
  if [[ ! -f "$PID_FILE" ]]; then
    printf '%s：没有启动记录。\n' "$SERVICE"
    continue
  fi
  PID=''
  read -r PID < "$PID_FILE" || true
  if [[ ! "$PID" =~ ^[1-9][0-9]{0,8}$ ]] || (( PID < 2 )); then
    printf '%s：无效 PID，拒绝停止。\n' "$SERVICE" >&2
    RESULT=1
    continue
  fi
  if ! kill -0 "$PID" 2>/dev/null; then
    rm -f -- "$PID_FILE"
    printf '%s：已停止，清理过期记录。\n' "$SERVICE"
    continue
  fi
  ARGS="$(ps -ww -p "$PID" -o args= 2>/dev/null || true)"
  MATCH=0
  case "$SERVICE" in
    backend) case "$ARGS" in *uvicorn*'--app-dir '"$ROOT/backend"*) MATCH=1 ;; esac ;;
    frontend) case "$ARGS" in *node*"$ROOT/frontend-app/node_modules/vite/bin/vite.js"*) MATCH=1 ;; esac ;;
  esac
  if (( MATCH == 0 )); then
    printf '%s：PID %s 不属于此项目服务，拒绝停止。\n' "$SERVICE" "$PID" >&2
    RESULT=1
    continue
  fi
  if ! kill -TERM "$PID" 2>/dev/null; then
    printf '%s：无法停止 PID %s。\n' "$SERVICE" "$PID" >&2
    RESULT=1
    continue
  fi
  for (( ATTEMPT=0; ATTEMPT<50; ATTEMPT++ )); do
    if ! kill -0 "$PID" 2>/dev/null; then break; fi
    sleep 0.2
  done
  if kill -0 "$PID" 2>/dev/null; then
    printf '%s：已请求停止，PID %s 仍在退出，请稍后检查。\n' "$SERVICE" "$PID" >&2
    RESULT=1
  else
    rm -f -- "$PID_FILE"
    printf '%s：已停止。\n' "$SERVICE"
  fi
done
exit "$RESULT"
