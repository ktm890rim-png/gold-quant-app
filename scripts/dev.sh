#!/usr/bin/env bash
# gold-quant-app — local dev helper.
#
# What this script does (safe, read-only checks only):
#   1. Resolves the project root and prints the effective trading mode
#      (DRY_RUN unless GOLDQUANT_LIVE=1 AND the master switch are set).
#   2. Runs backend demo checks: python syntax compile of backend +
#      gateway, strategy registry smoke import, and the test suite
#      (pytest when available, otherwise tests/run_tests.py).
#   3. Optionally runs a demo backtest when a CSV path is passed:
#         scripts/dev.sh --data /path/to/XAUUSD_M5.csv [--out /tmp/demo-out]
#   4. Prints the frontend dev instructions (it does NOT run npm for you).
#
# Safety: this script never enables live trading, never starts the MT5
# gateway, and never sends an order. Live mode stays gated behind
# GOLDQUANT_LIVE=1 + the app master switch in the code itself.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
BACKEND="${ROOT}/backend"
FRONTEND="${ROOT}/frontend-app"
GATEWAY="${ROOT}/mt5-gateway"
TESTS="${ROOT}/tests"

PYTHON="${PYTHON:-python3}"
DATA_CSV=""
OUT_DIR=""

while [ $# -gt 0 ]; do
  case "$1" in
    --data) DATA_CSV="${2:-}"; shift 2 ;;
    --out)  OUT_DIR="${2:-}";  shift 2 ;;
    -h|--help)
      echo "Usage: $0 [--data <ohlc.csv>] [--out <dir>]"
      echo "  Runs backend compile + registry + test checks, an optional"
      echo "  demo backtest, then prints frontend dev instructions."
      exit 0
      ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

echo "== gold-quant-app dev checks =="
echo "Project root : ${ROOT}"
if [ "${GOLDQUANT_LIVE:-0}" = "1" ] && [ "${GOLDQUANT_MASTER_LIVE_ENABLED:-0}" = "1" ] && [ "${GOLDQUANT_DRY_RUN:-1}" = "0" ]; then
  echo "Trading mode : LIVE (env gates armed — dev checks still send no orders)"
else
  echo "Trading mode : DRY_RUN / PAPER (default, safe)"
fi
echo

# ── 1. Backend syntax compile ──────────────────────────────────────────
echo "-- [1/4] Compiling backend + gateway python sources"
"${PYTHON}" -m compileall -q "${BACKEND}/app" "${GATEWAY}"
echo "   compile OK"
echo

# ── 2. Strategy registry smoke check ───────────────────────────────────
echo "-- [2/4] Strategy registry smoke check"
(
  cd "${BACKEND}"
  "${PYTHON}" - <<'PY'
from app.strategies.registry import STRATEGIES

assert STRATEGIES, "STRATEGY registry is empty"
magics = []
for key, entry in STRATEGIES.items():
    for field in ("name", "cls", "magic", "default_params", "param_grid", "description"):
        assert field in entry, f"{key}: missing registry field {field}"
    assert int(entry["magic"]) >= 51001, f"{key}: magic must be >= 51001"
    magics.append(int(entry["magic"]))
    print(f"   {key}: magic={entry['magic']} name={entry['name']}")
assert len(magics) == len(set(magics)), "duplicate magic numbers in registry"
print(f"   registry OK ({len(STRATEGIES)} strategies, magics unique)")
PY
)
echo

# ── 3. Test suite ──────────────────────────────────────────────────────
echo "-- [3/4] Running tests"
if [ -f "${TESTS}/run_tests.py" ]; then
  if "${PYTHON}" -c "import pytest" >/dev/null 2>&1; then
    (cd "${ROOT}" && "${PYTHON}" -m pytest "${TESTS}" -q)
  else
    "${PYTHON}" "${TESTS}/run_tests.py"
  fi
elif [ -d "${TESTS}" ]; then
  (cd "${ROOT}" && "${PYTHON}" -m pytest "${TESTS}" -q)
else
  echo "   (no tests/ directory found — skipping)"
fi
echo

# ── 4. Optional demo backtest ──────────────────────────────────────────
echo "-- [4/4] Demo backtest"
if [ -n "${DATA_CSV}" ]; then
  DEMO_OUT="${OUT_DIR:-/tmp/gold-quant-demo-out}"
  echo "   data: ${DATA_CSV}"
  echo "   out : ${DEMO_OUT}"
  (cd "${BACKEND}" && "${PYTHON}" -m app.demo_backtest --data "${DATA_CSV}" --out "${DEMO_OUT}")
  echo "   report: ${DEMO_OUT}/report.md"
else
  echo "   skipped (pass --data <ohlc.csv> to run it), e.g.:"
  echo "     scripts/dev.sh --data <path-to-XAUUSD_M5.csv> --out /tmp/gold-quant-demo-out"
fi
echo

# ── Frontend instructions (printed, not executed) ──────────────────────
cat <<EOF
== Frontend dev ==
  cd "${FRONTEND}"
  npm install        # first time only
  npm run dev        # Vite dev server (default http://localhost:5173)
  npm run build      # production build (serve over HTTPS for the PWA)

  The frontend talks to the backend only via src/services/api.ts
  (VITE_API_BASE, default /api, MOCK fallback when the API is down)
  and src/services/ws.ts (VITE_WS_URL, auto-reconnect).

== Backend API server (optional, needs fastapi + uvicorn) ==
  cd "${BACKEND}"
  pip install -r requirements.txt
  uvicorn app.main:app --host 127.0.0.1 --port 8000
  # REST: /health /strategies /backtest/run /risk/config   WS: /ws/xauusd

== MT5 gateway (Windows VPS only, DRY_RUN by default) ==
  python mt5-gateway/run_gateway.py
  # Live orders additionally require GOLDQUANT_LIVE=1 AND the in-app
  # master switch; every order must carry a hard stop-loss.
EOF
