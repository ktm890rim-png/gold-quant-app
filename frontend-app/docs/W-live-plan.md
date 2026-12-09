# W-live implementation plan

Owner-approved scope: browser-only gold-api.com spot ticks → UTC M5 aggregation (500 bars) → closed-bar ULTRA-B 52001 / causal PRO-DYN+G2 52002 → next observed bar open → riskEngine → one persistent $1000 paper account. No broker execution. Historical/demo seeds remain labelled; no cached or failed-fetch tick can execute.

- [x] Port numerical helpers, ABC candidates, PRO health, ULTRA time/sizing gates, causal revival and expiry; compare with Python prefix outputs.
- [x] Add shared history and live runtime; test bar alignment, no replay, gaps and close/next-open sequencing.
- [x] Add paper persistence/reset, magic reporting, mandatory SL/TP, daily $30 latched halt and protective exits; test safety.
- [x] Wire NightDesk, StrategyLib and F3 lines to shared state; keep agents visual only.
- [x] Run bun tests/build and python3 tests/run_tests.py; append codex-wlive.log with outcomes and app checks.


## Validation and execution notes

- `bun run build`: passed; `bun test`: 58 passed / 0 failed. Repository `python3 tests/run_tests.py`: 144 passed / 0 failed.
- Python/TypeScript reference parity: 24 independent 500-bar fixtures, 72 matching signals including 14 G2; tested PRO prefix invariance, two simultaneous magic fills, next-open execution, real observed-quote SL exits, G2 expiry across missing buckets, fixed daily $30 latch, UTC recovery, persistence and reset.
- Regenerate reference fixtures from repository root: `python3 frontend-app/tests/generate_wlive_reference.py`. Fixtures use NumPy seed 52001 and the actual Python strategy classes.
- `tests/wlive.spec.py` covers the browser flow with labelled API response fixtures. Chromium launch is blocked by this environment's sandbox; no screenshot/public-network live-feed verification is claimed.
- Keep the app open to run this browser simulator. The existing quote poll pauses when the document is hidden. Missing buckets remain missing; stale/cached observations never execute. Orders use the next observed open and protection exits use actual observed quotes, including gaps; there are no claimed broker Bid/Ask, spread or extra commission fills.
- Seed context can be demo when the chart history endpoint is unavailable. The UI labels that context explicitly. Strategies are armed for SIM, but only a valid closed live M5 signal passing all risk gates creates an order. Python source-close shadow-mother eligibility is preserved; actual next-open paper fills can differ, as described in the original port reports. No historical seed trade is replayed.

## In-app checks

1. NightDesk / GOLD TERMINAL: BALANCE $1,000.00 and live EQUITY; gold-api.com source timestamp/price updates; gateway offline. On failure keep last-good source values with STALE / 未连接.
2. M5 chart: seed labelled historical/demo; live M5 candle changes with real ticks and the next UTC :00/:05 bucket creates a new candle (max 500). OHLC window identifies seed versus LIVE.
3. NightDesk and StrategyLib: 52001 ULTRA-B and 52002 PRO-DYN+G2 causal show 运行中 (SIM), $500 initial sub-equity each, current PnL and measured win rate. Waiting for a strategy signal is normal; no forced trades.
4. After a fill: both strategy books, F3 cost/SL risk U/TP potential U/breakeven lines and bottom LOG use the shared paper positions; each fill identifies magic, strategy and gold-api.com source.
5. Reload preserves the account and positions. 重置模拟盘 restores $1000 and removes positions/history. Agents cannot generate paper fills and no MT5/live execution control is available.
