# Tests / PWA audit — 2026-12-05

Scope: tests, public PWA assets, index metadata and README only. No application
source changes.

## Baseline and spec decisions

- Baseline `python3 tests/run_tests.py`: **98/99 passed**, one failure.
  The gateway fake-live test enabled only `GOLDQUANT_LIVE=1`. The executor
  correctly also requires `GOLDQUANT_MASTER_LIVE_ENABLED=1`. The test now sets
  both locally and restores the environment; a separate negative test verifies
  that a disabled master switch prevents every broker send.
- `CODEX_TASK.md` says “Daily loss circuit breaker (default 3%)”; it does **not**
  specify a 3% hard cap. The task board does not add such a cap. The current
  `RiskConfig.__post_init__` rejects nonpositive/nonfinite daily limits but
  accepts 5%; `test_custom_daily_loss_limit_respected` already passed at
  baseline. The reported second failure / hard-cap discrepancy is therefore
  **not reproducible in this checkout**. The test explicitly asserts default
  3%, configured 5%, continued trading at 4% loss, and halt at exactly 5%.
  No skip, expected failure, weakening to 3%, or application edit was used.

## Added coverage

- Pending approval: no execution before approval; one paper fill on approval;
  repeat and concurrent approval blocked; risk rechecked at approval; rejected
  and expired signals never execute. Paper state is in memory, audit is fake.
- Real council discussion with fake providers: risk officer veto overrides
  bullish peers and prevents calling the commander. No external AI calls.
- NFP/CPI/FOMC blackout: both inclusive endpoints, reopening immediately outside
  the window, impact and currency filtering.
- Paper SL execution for long and short, stop-price fill and no second close.
  Valid point quotes cannot hit both a correctly sided SL and TP simultaneously;
  an explicit legacy-state overlap fixture tests defensive SL priority.
  Existing backtest coverage separately exercises same-bar OHLC SL/TP priority.
- PWA manifest structure, actual PNG dimensions/CRC/decompression, HTML asset
  references, Apple icon size, and CSS-derived palette consistency.

## PWA / integration findings

- All existing icons resolve and have declared sizes (192, 512, Apple 180).
- Manifest and HTML previously disagreed (`#131722` vs `#0b0e11`); both now use
  the gold theme accent `#c9a227`, with warm background `#171310` in the manifest.
- Static tests do not establish browser installability or offline operation.
- Vite forwards `/api` without removing that prefix, while core backend routes
  such as `/strategies` are registered at root. README documents a local ASGI
  adapter and production prefix rewrite; application sources are out of scope.

## Final verification

- `python3 tests/run_tests.py`: **112/112 passed across 8 files; 0 failed**.
- `python3 tests/test_ai.py`: **9/9 passed** (these nine also run in the suite).
- `python3 -m compileall -q tests`: passed.
- README/audit relative documentation links: all resolve.
