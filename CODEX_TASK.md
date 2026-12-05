# Task: Build gold-quant-app scaffold (XAUUSD / MT5)

Implement the complete project in this directory (~/workspace/gold-quant-app).
Owner's outline is the spec. Build WORKING code, not empty stubs, except where a
real MT5 terminal / broker account is physically required (there the code must
be complete but default to DRY_RUN).

## Hard safety rules (non-negotiable, encode in code + README)
- Default mode is PAPER / DRY_RUN. Live trading requires explicit env
  GOLDQUANT_LIVE=1 AND a config flag; otherwise order executor refuses live sends.
- Every order MUST have a hard stop-loss. No SL -> reject.
- Lot cap: default lot 0.01, hard max lot 0.03 in risk config; above -> reject.
- Daily loss circuit breaker (default 3%), max concurrent positions, max spread
  filter must exist in risk_manager and be enforced by order_executor/scheduler.
- NEVER import or start any existing live trader from ~/workspace/mt5-trader.
  That project is read-only reference + data source only. Do not modify it.
- No credentials anywhere in code. MT5 login/password read from env only.

## Layout to create exactly
gold-quant-app/
  README.md  (setup, safety rules, how to run demo + backtest + tests)
  mt5-gateway/
    mt5_connector.py   # init/reconnect/heartbeat, account+positions sync; graceful stub when MetaTrader5 pkg or terminal absent
    order_executor.py  # spread check (compute spread in points from symbol point, configurable max), SL mandatory, lot cap, magic isolation, dry-run mode
    tick_streamer.py   # poll tick/bars, async callback / websocket-ready generator; stub-safe without MT5
  backend/
    requirements.txt   # fastapi, uvicorn, pandas, numpy, pydantic (do NOT pip install fastapi in this task; code must import-guard so backtest/tests run without it)
    app/
      main.py          # FastAPI app if fastapi available; else a __main__ hint. REST: /health, /strategies, /backtest/run, /risk/config ; WS /ws/xauusd stub
      api/ (__init__.py, routes.py with the route logic separated so it is testable without fastapi if feasible)
      core/
        risk_manager.py  # daily loss halt, spread check, position/lot limits, panic close-all plan
        scheduler.py     # multi-strategy scheduler keyed by magic number, start/pause all, panic()
      strategies/
        base.py          # BaseStrategy from owner's outline: generate_signals(df)->df with signal/sl/tp cols, on_tick hook
        orb_breakout.py        # opening range breakout (session range, configurable)
        ema_atr_trend.py       # EMA trend + ATR stop/tp
        bollinger_reversion.py # Bollinger mean reversion
        session_breakout.py    # London/NY session high-low breakout with session time filter
        atr_trailing.py        # ATR trailing-stop component usable via on_tick + as a strategy wrapper
        registry.py            # STRATEGIES dict: name -> {class, magic, default_params, param_grid, description}
      backtest/
        engine.py        # pandas event-ish backtest: next-bar execution, spread+slippage+per-trade cost, SL/TP intrabar (conservative: SL before TP on same bar), equity curve, metrics: total return, max drawdown, win rate, profit factor, sharpe, trades, avg win/loss; returns dict + trades list + equity series
        mining.py        # grid search over registry param_grid, rank Top10 by a score that penalises drawdown, plus recommendation() that labels each result: DEPLOY_PAPER / OBSERVE / REJECT with reasons in Chinese
        ai_generator.py  # SAFE keyword/template mapper: Chinese/English natural language -> existing strategy + params + a generated strategy .py text file content (never exec generated code)
        data_validation.py # validate OHLC csv: monotonic time, interval gaps (weekend gaps allowed), high>=low, open/close in range, zero prices; return report dict
      demo_backtest.py   # runnable: python3 -m app.demo_backtest --data <csv> --out <dir>; validates data, runs ALL registry strategies, runs small grid mining for 2 strategies, writes report.json + report.md (Chinese, with per-strategy metrics table, trade counts, recommendation labels+reasons, dataset path/range/rows/validation result)
  frontend-app/
    package.json (react, typescript, lightweight-charts), tsconfig.json, index.html, vite config
    src/pages/Dashboard.tsx, ChartView.tsx (use owner's lightweight-charts skeleton, completed), StrategyLib.tsx, BacktestLab.tsx
    src/services/api.ts, ws.ts
    Pages must be real components calling the services (mock fallback data allowed, clearly labelled MOCK).
  tests/
    test_strategies.py  # each strategy returns signals df with required cols on synthetic OHLC
    test_risk.py        # no-SL reject, lot cap, daily loss halt, spread reject (fake mt5 module injected)
    test_backtest.py    # metrics sane on synthetic data; engine runs a strategy end-to-end
  Use only pandas/numpy/stdlib in backend core so tests run with python3 -m pytest or plain python3 if pytest missing (make tests also runnable via a run_tests.py fallback).

## Data for your own smoke check (read-only)
~/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261123.csv (time,open,high,low,close,volume)
You may run demo_backtest on the first 5000 rows only for a quick smoke check if full is slow.
Do NOT copy the csv into this project.

## Done criteria
- All files above exist and python files compile (python3 -m compileall).
- tests pass.
- demo_backtest smoke run produces report.md/report.json.
- Print a final summary: files created, test results, smoke backtest headline numbers.
