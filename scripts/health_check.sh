#!/usr/bin/env bash
# HTTP availability only: an available API does not imply MT5/AI is connected.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
command -v curl >/dev/null 2>&1 || { printf '缺少 curl。\n' >&2; exit 1; }
PORT="${GOLDQUANT_API_PORT:-8000}"
if [[ ! "$PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$PORT < 1 || 10#$PORT > 65535 )); then
  printf '无效的 GOLDQUANT_API_PORT。\n' >&2
  exit 1
fi
RESULT=0
printf '本地接口状态：http://localhost:%s\n' "$PORT"
printf '%-24s | %-8s | %s\n' '接口' 'HTTP' '状态'
printf '%s\n' '-------------------------+----------+--------------'
for ENDPOINT in /paper/account /auto/status /gateway/status /ai/providers; do
  if CODE="$(curl --noproxy '*' --silent --output /dev/null --write-out '%{http_code}' \
    --connect-timeout 2 --max-time 5 "http://localhost:$PORT$ENDPOINT")"; then
    case "$CODE" in
      2??) STATUS='正常（可访问）' ;;
      *) STATUS='异常（HTTP）'; RESULT=1 ;;
    esac
  else
    CODE="${CODE:-000}"
    STATUS='异常（连接失败）'
    RESULT=1
  fi
  printf '%-24s | %-8s | %s\n' "$ENDPOINT" "$CODE" "$STATUS"
done
printf '说明：仅检查接口可访问性；网关连接及 AI 配置请查看接口返回内容。\n'
exit "$RESULT"
