# Gold Quant deployment runbook

These files deploy a **paper-only Linux backend and static frontend** and provide
a separate Windows MT5 gateway launcher. Nothing here enables live trading by
default. Do not import/start the existing `~/workspace/mt5-trader` project.

## What runs where

| Component | Host | Connection / responsibility |
| --- | --- | --- |
| React/PWA static build + Nginx | Linux | Browser UI; `/api/` and `/ws/` proxy to backend |
| FastAPI, paper state, audit | Linux container | One worker; no Linux MetaTrader5 package or terminal |
| Gateway + MetaTrader5 Python package | Windows VPS | Local polling and execution next to MT5 terminal |
| Broker MT5 terminal | Same Windows user/session | Broker quotes, account and actual execution |
| TLS/auth reverse proxy | Linux ingress, provision separately | HTTPS/WSS, access control, then localhost:8080 |

**Current production blocker:** this repository's `run_gateway.py` has no network
listener/transport to the Linux backend. `gateway_routes` expects an injected
client; current local login-manager wiring is not a cross-machine bridge. Merely
running these processes on two machines does not connect the App's master switch,
login panel, trading controls, positions, or panic action to Windows. There is no
supported gateway URL environment variable to set. The WebSocket may serve stub
market data. Treat the split topology as a target architecture until a reviewed,
authenticated bridge synchronizes commands, safety state, account/positions and
acknowledgements. Do not approve App-controlled live trading across this gap.
Some optional API groups are import-guarded; verify actual endpoint availability
via `/openapi.json` instead of treating a healthy process as complete integration.

## Local development

Prerequisites: Python 3.12, Node.js 22/npm, and two terminals. From the repo root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
# Terminal 1: safe defaults override any local .env gates.
cd backend
GOLDQUANT_LIVE=0 GOLDQUANT_MASTER_LIVE_ENABLED=0 GOLDQUANT_DRY_RUN=1 \
  ../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```bash
# Terminal 2, from repo root
cd frontend-app
npm install
# Preserve Vite config/HMR and add the missing dev-only API prefix rewrite.
VITE_API_BASE=/api node --input-type=module -e '
import { createServer } from "vite";
const server = await createServer({ server: {
  host: "127.0.0.1",
  proxy: { "/api": {
    target: "http://127.0.0.1:8000",
    changeOrigin: true,
    rewrite: (path) => path.replace(/^\/api/, "")
  } }
} });
await server.listen();
server.printUrls();
'
```

Open http://localhost:5173. The inline Vite startup retains the repository config
and adds `/api` prefix stripping, matching the backend's root routes; the existing
`/ws` proxy remains active. Plain `npm run dev` currently lacks that rewrite and
may cause API failures/MOCK fallbacks. Direct backend smoke check:
`curl -fsS http://127.0.0.1:8000/health`. Do not mistake MOCK/offline UI or synthetic
quotes for a connected broker.

## Paper on Linux with Compose

Requires Docker Engine with Compose **2.23.1 or later** (inline Nginx config).
Run commands from the repository root. Compose paths resolve relative to `deploy/`.
The frontend is a prebuilt static mount, so build it before starting containers:

```bash
(cd frontend-app && npm install && VITE_API_BASE=/api VITE_WS_URL= npm run build)
# Local operator file; do not commit. No MT5 password is needed on Linux.
(umask 077; cat > deploy/backend.env <<'ENV'
GOLDQUANT_SYMBOL=XAUUSD
GOLDQUANT_TIMEFRAME=M5
GOLDQUANT_MASTER_LIVE_ENABLED=0
GOLDQUANT_DRY_RUN=1
ENV
)
docker compose -f deploy/docker-compose.yml config --quiet
docker compose -f deploy/docker-compose.yml up -d --build
curl -fsS http://127.0.0.1:8080/api/health
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml logs --tail=100 backend frontend
```

`GOLDQUANT_LIVE` is deliberately **unset/absent** from Compose and the example
env file. Compose pins master off and dry-run on, overriding env_file entries, so
this Linux stack remains paper. Shell variables do not automatically enter the
container. Use `GOLDQUANT_ENV_FILE=/absolute/path/to/backend.env` to choose another
runtime env file; the default is `deploy/backend.env`. Do not display resolved
Compose configuration containing secrets in logs; `config --quiet` avoids that.
Keep all filled env files outside version control; existing ignore rules may not
cover `*.env` filenames, so verify before any future commit. Do not pass MT5
credentials or live gates to frontend containers.

The Dockerfile uses Python slim, installs backend requirements, copies only
`requirements.txt` and `app/`, and runs as UID 10001. It does not copy root/backend
`.env`, gateway code, broker credentials or the reference dataset. Keep application
source free of secrets. The backend directory is the build context: for remote
builders, stage a clean context with only those two inputs so local secrets are
not transmitted as context. No secret build arguments are needed.

Nginx serves `frontend-app/dist` read-only, strips `/api/` before forwarding root
backend routes, forwards WebSocket upgrade headers, and supports SPA fallback.
Frontend Vite variables are **build-time, public values**; changing a container env
file does not rebuild JavaScript. Use `/api` and the same-origin WS default. Never
put passwords/AI keys in `VITE_*`. The dist directory must already exist; Compose
refuses to silently create an empty mount. Rebuild frontend and restart frontend
after updates. Review dependency versions/lockfiles and pin image digests for a
repeatable production release; these starter files use upstream moving tags.

The backend is not published on the host. Frontend binds `127.0.0.1:8080` by default
(change port with `GOLDQUANT_HTTP_PORT`, not exposure). From another machine use an
SSH tunnel or approved TLS ingress. SQLite/in-memory services require **one worker
and one backend replica**; this configuration is not a multi-process state bus.
The named `backend-data` volume stores configured paper state and JSONL audit data;
other in-memory state is lost at restart, and components need to use the configured
audit path to persist their events. Do not assume every module is durable.

## HTTPS/PWA and production networking

Provision a domain and trusted TLS reverse proxy forwarding to Linux localhost:8080.
Preserve `/api/` and `/ws/` at this outer proxy; the inner Nginx does the API rewrite.
Pass WebSocket upgrades, allow long WS connections, and use HTTPS/WSS throughout.
PWA installation/service workers require a secure context (localhost is the local
development exception). Validate certificate renewal and mobile install/update.
Put authentication/authorization in front of the **entire** site including API/WS
and docs; these files do not implement it. Do not expose broker login/trading
endpoints unauthenticated. Keep Linux 8000 private; expose only approved TLS ingress.

For the target Windows topology follow [windows/README.md](windows/README.md).
MT5 runs locally on Windows, never inside this Linux image. Keep broker credentials
on Windows. A future bridge must use a VPN/private link plus authenticated encrypted
transport; Windows RDP is admin-only. No Windows inbound gateway port is needed for
the current standalone runner. Linux AI analysis and standalone Windows execution
are separate processes; do not claim they form an integrated AI execution loop.

## Environment reference

Defaults below describe repository behavior or explicit deployment settings. Blank
values can parse differently between modules: use explicit safe booleans and omit
unused numeric settings. Risk settings must also be verified in the active runtime
risk configuration; an env entry alone does not prove every execution path uses it.

| Variable | Safe/default value | Scope / purpose |
| --- | --- | --- |
| `GOLDQUANT_LIVE` | **unset** (launcher pins `0` in paper child) | Exact `1` is required by executor; never sufficient alone |
| `GOLDQUANT_MASTER_LIVE_ENABLED` | `0` | App/config master gate; Linux Compose forces `0` |
| `GOLDQUANT_DRY_RUN` | `1` | Must explicitly be `0` for live; Compose forces `1` |
| `GOLDQUANT_ENV_FILE` | `./backend.env` relative to deploy | Compose runtime env file selector, not Python dotenv |
| `GOLDQUANT_HTTP_PORT` | `8080` | Compose host loopback port |
| `VITE_API_BASE` / `VITE_WS_URL` | `/api` / omitted or empty | Public frontend build config; WS defaults to same origin |
| `GOLDQUANT_SYMBOL` / `GOLDQUANT_TIMEFRAME` | `XAUUSD` / `M5` | Exact broker symbol and bar interval |
| `GOLDQUANT_MT5_SERVER` / `GOLDQUANT_MT5_LOGIN` | unset | Windows broker server / integer account number |
| `GOLDQUANT_MT5_PASSWORD` | unset | Windows-only secret, environment at runtime |
| `GOLDQUANT_MT5_TERMINAL_PATH` | unset | Windows terminal64.exe path; required by live launcher |
| `GOLDQUANT_MT5_TIMEOUT_MS` / `GOLDQUANT_MT5_PORTABLE` | `60000` / `0` | MT5 initialize timeout / portable mode |
| `GOLDQUANT_DEFAULT_LOT` / `GOLDQUANT_HARD_MAX_LOT` | `0.01` / `0.03` | Default lot / hard per-order cap; never increase cap |
| `GOLDQUANT_MAX_POSITIONS` / `GOLDQUANT_MAX_TOTAL_LOT` | `3` / `0.03` | Concurrent positions / aggregate lot cap |
| `GOLDQUANT_DAILY_LOSS_LIMIT_PCT` | `3.0` | Daily-loss circuit breaker |
| `GOLDQUANT_MAX_SPREAD_POINTS` / `GOLDQUANT_POINT` | `350` / `0.01` | Spread cap in broker points / point size; verify symbol specs |
| `GOLDQUANT_STRATEGIES` | empty means all in gateway | Explicit comma-separated reviewed strategy keys recommended |
| `GOLDQUANT_BARS` / `GOLDQUANT_POLL_SECONDS` | `300` / `1.0` | Gateway history window / poll cadence |
| `GOLDQUANT_HEARTBEAT_SECONDS` / `GOLDQUANT_SYNC_SECONDS` | `30` / `5` | Gateway heartbeat / account sync cadence |
| `GOLDQUANT_RECONNECT_MAX_SECONDS` | `60` | Gateway reconnect backoff ceiling |
| `GOLDQUANT_STOP_FILE` / `GOLDQUANT_PANIC_FILE` | unset | Windows operator-selected stop/panic sentinel paths |
| `GOLDQUANT_LOG_LEVEL` | `INFO` | Gateway logging verbosity |
| `GOLDQUANT_PAPER_STATE` | Compose: `/var/lib/goldquant/paper_state.json` | Persistent paper-account file |
| `GOLDQUANT_PAPER_BALANCE` | `10000` | Initial paper balance; reset changes simulated state |
| `GOLDQUANT_AUDIT_LOG` | Compose: `/var/lib/goldquant/audit.jsonl` | Audit JSONL path for participating modules |
| `GOLDQUANT_TRADING_MODE` | `auto` | Existing manual-trader mode selection; verify API wiring |
| `GOLDQUANT_DATA_DIR` / `GOLDQUANT_LOG_DIR` | repo-derived | Optional application path overrides; mount external data read-only |
| `XAI_API_KEY` / `XAI_BASE_URL` / `GROK_MODEL` | unset / provider default / default | Optional backend Grok provider |
| `AI_COMPAT_API_KEY` / `AI_COMPAT_BASE_URL` / `AI_COMPAT_MODEL` / `AI_COMPAT_NAME` | unset | Optional compatible provider; secret stays server-side |
| `CODEX_BIN` / `CODEX_MODEL` | provider defaults | Optional actual Codex CLI; not installed/configured by this image |

No owner-confirmation env variable is implemented. Windows uses the explicit
`-OwnerConfirmedLive` switch as an operator attestation; document approval separately.

## Go-live checklist: all items must pass

- [ ] Resolve and review the backend/Windows transport integration gap above; prove
  the App's master switch and stop/panic actions reach the actual executor. Fail
  closed on disconnect, stale quotes and missing acknowledgements. No go-live on
  the current disconnected topology.
- [ ] Obtain **explicit owner confirmation** for the exact account, broker server,
  symbol, strategy allowlist, initial lot, risk limits and rollout window. Preserve
  a dated record. No prior demo run, AI recommendation or login counts as consent.
- [ ] Complete demo/paper forward testing with real terminal connectivity; verify
  data freshness, account identity and supported symbol/filling modes. MOCK/stub
  data and HTTP 200 health responses cannot satisfy this check.
- [ ] Verify every order has a hard SL, default lot is `0.01`, hard max is `0.03`,
  daily-loss halt is `3%`, and configured position, aggregate-lot and spread limits
  reject unsafe orders. Exercise missing-SL, oversized-lot and circuit-breaker cases.
- [ ] Verify one execution instance, terminal Algo Trading permissions, account
  trade permissions, restart behavior, audit retention and alert delivery. Test
  manual emergency close directly in MT5, not only a UI plan.
- [ ] Verify HTTPS/WSS, authenticated ingress, private bridge/firewall restrictions,
  secrets isolation, backups and an operator present for the first live session.
- [ ] Only after approval, set the Windows execution process gates **together** to
  `GOLDQUANT_LIVE=1`, `GOLDQUANT_MASTER_LIVE_ENABLED=1`, `GOLDQUANT_DRY_RUN=0`, and
  invoke the launcher with `-OwnerConfirmedLive`. Verify the active App/config
  master switch as well; Linux environment changes do not control Windows today.
- [ ] Independently confirm actual process mode/account, start with the approved
  minimum lot, monitor broker fills/rejects and reconcile positions. Any missing
  gate/confirmation blocks live startup. Keep this Linux Compose stack paper-only.

## Operations, backup and rollback

Use `docker compose -f deploy/docker-compose.yml logs --tail=100` and `/api/health`
for process diagnosis; inspect `/api/gateway/status` and real MT5 separately for
connectivity. Investigate MOCK labels, missing routes and rejected API calls.
No generated strategy text or downloaded strategy is authorized for execution by
deployment alone; follow the repository's strategy freeze/owner review requirements.

Before upgrades, stop execution on Windows gracefully, check broker positions,
then `docker compose -f deploy/docker-compose.yml stop` for consistent paper-file
backup. Back up the named backend-data volume with an approved Docker volume backup
tool, plus a separate encrypted backup of runtime configuration. Test restoration
to paper first. `down` preserves named volumes; **`down -v` deletes paper/audit data**.
Pin a release/revision and retain the previous backend image and frontend dist.
After rebuilding backend/static assets, recreate services and verify health, API
routing, WS and UI source labels. To roll back, restore the known-good source/image
and static build, restore compatible state if needed, and recreate in paper mode.
These files do not provide database schema migration or automatic live rearming.

For an incident, disable future launches/restarts, use STOP/Ctrl+C to stop the
Windows loop, and reconcile/close positions in MT5 as required. Panic may produce
only a plan; verify fills. Disabling `GOLDQUANT_LIVE`/master or setting DRY_RUN stops
future live actions after process/config refresh but **does not close existing
positions**, and may also block programmatic closes. Do not rely on a Linux
restart or App button to stop a disconnected Windows process. Require fresh owner
confirmation before any return to live execution.
