# Gold Quant App

XAUUSD research, backtesting and MT5 trading dashboard with a React PWA,
FastAPI backend, paper account, manual/semi/automatic execution, AI analysis
and an agent council. Default execution is **PAPER / DRY_RUN**. MOCK or stub
market data is demonstration data, not broker quotes.

## Setup and tests

Use Python 3.11+ and a current Node.js LTS release. From the repository root:

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r backend/requirements.txt
python3 tests/run_tests.py
python3 tests/test_ai.py
```

The test runner needs pandas/numpy but does not require pytest, FastAPI or a
real MT5 terminal. AI tests use fake transports without network calls. Tests
are also compatible with `python3 -m pytest tests` when pytest is installed.
PWA metadata and PNG integrity checks are included in the plain Python suite.
See [audit notes](tests/AUDIT_NOTES.md) for spec decisions and coverage limits.

## Backend and frontend

Run the root-route API directly (health at `http://127.0.0.1:8000/health`,
OpenAPI at `/docs`):

```bash
python3 -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

The frontend defaults to `/api`. The checked-in Vite proxy forwards that
prefix unchanged, while the core API exposes root routes. For local integrated
use, run this adapter **instead of** the command above; it exposes both paths
and retains `/ws/xauusd`, without modifying application files:

```bash
PYTHONPATH=backend python3 - <<'PY'
import uvicorn
from fastapi import FastAPI
from app.main import app
local = FastAPI()
local.mount('/api', app)
local.mount('/', app)
uvicorn.run(local, host='127.0.0.1', port=8000)
PY
```

In another terminal:

```bash
cd frontend-app
npm install
npm run dev
# Open http://localhost:5173
npm run build
npm run preview
```

`npm run preview` serves the production build; configure a reverse proxy for
API/WS requests when testing the integrated production setup. In deployment,
serve `frontend-app/dist` over HTTPS, strip `/api/` before forwarding to the
backend, and forward `/ws/` with WebSocket upgrade headers. Keep the API and
MT5 host behind controlled network access. See [deployment notes](docs/DEPLOY.md).

Service worker registration is enabled in production, or explicitly in dev
with `VITE_ENABLE_SW_DEV=1`. HTTPS (localhost excepted) is required. Android
Chrome offers Install/Add to Home screen; iOS Safari offers Share → Add to Home
Screen. The manifest uses the antique-gold accent `#c9a227` and warm background
`#171310`, with 192/512 PNG icons and a 180-pixel Apple icon. Static tests check
metadata/assets; verify installation and offline behavior in a real browser.

## Backtest demo

Supply your own CSV with `time,open,high,low,close,volume`:

```bash
PYTHONPATH=backend python3 -m app.demo_backtest \
  --data /absolute/path/to/ohlc.csv --out /tmp/goldquant-demo --max-rows 5000
```

The demo validates OHLC data, runs registered strategies, mines parameters and
writes `report.json` and Chinese `report.md`. Signals execute at the next bar's
open; SL wins when SL and TP are hit on the same bar. Spread, slippage and
trade costs are included. Recommendations are research/paper suggestions.
The existing `~/workspace/mt5-trader` project is read-only reference/data only:
never import or start its trader, modify it, or copy its dataset into this repo.

## MT5 gateway

Real MT5 requires Windows, the terminal and the `MetaTrader5` Python package.
From the repo root on that host (PowerShell):

```powershell
python -m pip install MetaTrader5
$env:GOLDQUANT_LIVE = '0'
$env:GOLDQUANT_MASTER_LIVE_ENABLED = '0'
$env:GOLDQUANT_DRY_RUN = '1'
python mt5-gateway/run_gateway.py --once
# Omit --once for the continuous loop.
```

Without a terminal/package the connector supports a stub path. DRY_RUN
execution simulates orders; the separate backend paper account tracks virtual
positions and balance. Set MT5 credentials in the process environment only.
Live operation requires **all three**: `GOLDQUANT_LIVE=1`,
`GOLDQUANT_MASTER_LIVE_ENABLED=1`, and `GOLDQUANT_DRY_RUN=0`. The gateway process
must receive those values; a frontend toggle alone does not set another
process's environment. The executor rechecks the live and master gates before
sends, including management operations. See [gateway details](mt5-gateway/README.md).

## Environment variables

Real environment values take priority over the config loader's root `.env`
and `backend/.env`. Use `.env.example` as a names template; blanks are not
necessarily equivalent to unset defaults. Prefer explicit safe values for
mode switches. Vite values belong in `frontend-app/.env.local` and are embedded
at build time: **never put secrets in `VITE_*` variables**.

| Variable | Default when unset | Purpose |
| --- | --- | --- |
| `GOLDQUANT_LIVE` | disabled | Must be exactly `1` to satisfy live env gate |
| `GOLDQUANT_MASTER_LIVE_ENABLED` | disabled | Independent live master switch |
| `GOLDQUANT_DRY_RUN` | `1` | Must explicitly be `0` for live gateway mode |
| `GOLDQUANT_TRADING_MODE` | `auto` | `auto`, `semi` (approval queue), `manual`; independent of paper/live |
| `GOLDQUANT_SYMBOL`, `GOLDQUANT_TIMEFRAME` | `XAUUSD`, `M5` | Gateway instrument/timeframe |
| `GOLDQUANT_MT5_SERVER`, `GOLDQUANT_MT5_LOGIN`, `GOLDQUANT_MT5_PASSWORD` | empty / `0` / empty | Broker connection secrets; environment only |
| `GOLDQUANT_MT5_TERMINAL_PATH` | empty | Optional terminal executable path for connector |
| `GOLDQUANT_MT5_TIMEOUT_MS`, `GOLDQUANT_MT5_PORTABLE` | `60000`, disabled | Terminal initialization |
| `GOLDQUANT_DEFAULT_LOT`, `GOLDQUANT_HARD_MAX_LOT` | `0.01`, `0.03` | Per-order default and hard cap |
| `GOLDQUANT_DAILY_LOSS_LIMIT_PCT` | `3.0` | Positive configurable daily-loss limit; 3% is a default, not a hard cap |
| `GOLDQUANT_MAX_POSITIONS`, `GOLDQUANT_MAX_TOTAL_LOT` | `3`, `0.03` | Concurrent exposure limits |
| `GOLDQUANT_MAX_SPREAD_POINTS`, `GOLDQUANT_POINT` | `350`, `0.01` | Spread filter and symbol point |
| `GOLDQUANT_STRATEGIES`, `GOLDQUANT_BARS` | all, `300` | Gateway strategy selection and history length |
| `GOLDQUANT_POLL_SECONDS` | `1.0` | Gateway polling interval |
| `GOLDQUANT_STOP_FILE`, `GOLDQUANT_PANIC_FILE` | empty | Gateway stop/panic control file paths |
| `GOLDQUANT_PAPER_BALANCE`, `GOLDQUANT_PAPER_STATE` | `10000`, app data path | Virtual initial balance and paper persistence path |
| `GOLDQUANT_HOST`, `GOLDQUANT_PORT` | `127.0.0.1`, `8000` | `python -m app.main` server binding; explicit uvicorn flags take precedence |
| `GOLDQUANT_API_HOST`, `GOLDQUANT_API_PORT` | `127.0.0.1`, `8000` | Settings fields; not uvicorn CLI overrides |
| `GOLDQUANT_DATA_DIR`, `GOLDQUANT_LOG_DIR` | repo `data/`, `logs/` | Settings paths |
| `GOLDQUANT_REFERENCE_DATA_PATH` | empty | Optional read-only reference CSV |
| `GOLDQUANT_BT_INITIAL_BALANCE` | `10000` | Backtest settings default |
| `GOLDQUANT_BT_SPREAD_PRICE`, `GOLDQUANT_BT_SLIPPAGE_PRICE`, `GOLDQUANT_BT_COST_PER_TRADE` | `0.30`, `0.05`, `0.36` | Backtest settings; individual entry points may use explicit arguments |
| `GOLDQUANT_CONTRACT_SIZE` | `100` | XAUUSD contract-size setting |
| `CODEX_BIN`, `CODEX_HOME`, `CODEX_MODEL` | provider defaults | Real Codex CLI provider configuration |
| `XINGCHI_API_KEY` | empty | Codex subprocess credential |
| `XAI_API_KEY`, `XAI_BASE_URL`, `GROK_MODEL` | empty, xAI endpoint, provider default | Grok provider |
| `AI_COMPAT_API_KEY`, `AI_COMPAT_BASE_URL`, `AI_COMPAT_MODEL`, `AI_COMPAT_NAME` | empty / provider defaults | Compatible AI endpoint; missing config disables provider |
| `AGENT_PROVIDER_<ROLE>`, `AGENT_TIMEOUT_S` | available-provider rotation, `60` | Council provider binding and timeout |
| `VITE_API_BASE`, `VITE_WS_URL` | `/api`, same-origin `/ws/xauusd` | Frontend REST/WS destinations |
| `VITE_ENABLE_SW_DEV` | disabled | Opt into service worker in development |

## Safety model

- Every entry needs a valid hard stop-loss on the correct side. Missing or
  invalid SL is rejected; app execution stays behind the risk gate.
- Default lot is 0.01; no order above the 0.03 hard maximum. Position count,
  total lots, spread, per-trade risk and account breakers are enforced.
- Daily loss defaults to 3% of day-start equity and is configurable. At or
  beyond the limit, new orders halt. Panic blocks new orders and initiates a
  close plan; actual closes depend on the executor, connectivity and live gates.
- Semi-auto signals await explicit approval, expire, execute at most once,
  and pass risk checks again at approval. Manual mode does not bypass risk.
- News blackouts block new entries around configured high-impact events.
  Calendar templates require verification against official schedules.
- AI opinions cannot bypass risk. Council risk-officer veto blocks council
  approval; unavailable AI abstains. Generated strategy text is never executed
  by the natural-language template generator.
- Strategy magic numbers isolate ownership. New user strategies follow
  [strategy intake](STRATEGY_INTAKE.md); the strategy freeze remains in force.
- Never commit credentials or a populated `.env`. Paper/backtest success does
  not establish readiness for live trading. MOCK/stub status and the health
  endpoint's environment flag alone do not establish that live execution is armed.
