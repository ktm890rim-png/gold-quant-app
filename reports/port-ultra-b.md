# ULTRA-B 红线 intake port — PARTIAL

Date: 2026-12-05 UTC. Key `ultra_b`; name `ULTRA-B 红线`; magic **52001**.
Registry and class defaults: `lifecycle="observe"`, `enabled=False`.
No scheduler registration, lifecycle-state file, paper/live enablement, or order submission was performed.

## Scope and implementation

Read in full: the standalone, `base.py`, `user_lib/_TEMPLATE.py`,
`user_registry.py`, `STRATEGY_INTAKE.md`, and `CODEX_TASK.md`.
Source: `user-strategies/originals/fixedpro-q1-ultra-20261108/fixedpro-q1-ULTRA-B-standalone-20261108.py`.
Source SHA-256: `459298a37f2c0edbf693e6c1a2fb394aa84ca2494766515dbf6d741c24b4c5e9`.
The original archive and mt5-trader files were not edited. The port has no runtime dependency on those files.

Implementation sequence: copy source price/indicator/selection helpers; adapt UTC gates and G2 entry decisions to the signal frame; append the registration; compare all archived decisions; run source assertions, backend backtests and the required suite; document compatibility gaps.
Only this task's three allowed repository paths were written: `backend/app/strategies/user_lib/ultra_b.py`, the appended ULTRA-B block in `backend/app/strategies/user_registry.py`, and this report. Another intake (`pro_dyn_g2_causal.py` and its registry appendix) appeared concurrently and was not edited by this task.

### Preserved decision rules

- Source Wilder ATR(14), seeded by SMA(14), then finite-value SMA(40) ATR base. The app's differently seeded ATR helper is deliberately not substituted.
- Original unique seven-bar swings, three-right-bar confirmation, alternating swing compression, E1 five-wave impulse/ABC correction conditions and 24-bar confirmation search. E1 long/short stops first use C extreme minus/plus 0.2 ATR. Q1 reconstructs that C extreme **with the original floating-point arithmetic**, uses `sl_k=0.0`, and TP is signal close plus direction × 1.5 × absolute initial risk. Revival inherits the mother's exact stop and target; neither is recomputed around a later fill.
- A-C1 warmup NaNs pass; otherwise ER20 must be **<0.35**. Width must satisfy **0 < width <=45.0**, signed initial risk **>=1.0**, and absolute risk **<=3.8 × ATR base** with finite ATR base.
- PRO-DYN: long risk/box-width >=0.20; short width >=30.0 or risk/box-width <=0.25. No extra ULTRA rbr cap is introduced.
- Score: long width [25,35] →95; short width [30,35] →85; long width <25 →80; everything else →70.
- Base T-Gate uses UTC signal-bar timestamps: block 12:00 through 12:25 inclusive; block hour 19 when score <95. Neither the prose-only 12:30 nor 20:30 extensions is used.
- Source-close shadow base book: first candidate at a bar wins even if it fails gates; ignore candidates while a base position is open; SL before TP; no new base entry on a base exit bar. This reproduces mother selection without pretending the app supplies execution callbacks.
- G2 is generated only from stopped **base** mothers with score >=80 and mother risk >=4.0. Stop-bar overshoot must be <=0.18R. If that bar closes strictly back inside the stop, confirmation is its own close. Otherwise only the immediately following bar may confirm: close must be strictly inside the stop and strictly beyond the stop bar's `(open+close)/2`. No future adverse-window filter, delay=1, repeated confirmation search, or G2-of-G2 recursion is used.
- G2 is a **fresh nonzero signal on its confirmation bar**, with the mother's score, SL and TP. It never rewrites the mother entry. Source code does **not** reapply T-Gate, PRO health gates or ATR risk filtering to G2; the port preserves that distinction.
- V-Sizing metadata: score >=80 and mother initial risk <=12.5 →`intended_lot=0.03`; otherwise 0.02. For G2 the standalone's `vsizing_size_fn(parent)` uses **mother risk**, not confirmation-entry risk. Constants retained exactly: `USD_PT_FULL=2.0`, `COST_FULL=0.36`, `MAX_RISK_ATRBASE=3.8`, `MAX_BOX_WIDTH=45.0`, `MIN_INIT_RISK=1.0`.

### Contract gaps, deviations and inherited limitations

**Status is PARTIAL; these backtests do not assert execution equivalence.**

| Area | Standalone versus this app port |
|---|---|
| Entry/fill time | Standalone opens at signal/confirmation-bar **close**. The port emits on that bar; backend engine fills at the **next bar open**. No shifting backward, replacing market prices or custom execution engine is used. A last-bar signal cannot execute in the app. |
| V-Sizing and costs | Contract has no per-signal lot/commission field consumed by the backend engine. `intended_lot` records 0.02/0.03 faithfully; backend backtests below use fixed **0.02** lot. Standalone values are 2U/point and 0.36U commission at 0.02, 3U/point and 0.54U at 0.03. App fixed sizing/costs do not implement that variable exposure. Constants in the shadow selector do not override engine settings. |
| Spread, slippage and gaps | Standalone uses exact SL/TP prices even through gaps and only its fixed commission. Primary app runs use spread 0.30, slippage 0.05 per side, commission 0.36. App may fill at a gap open, and revalidates SL/TP against actual entry, potentially rejecting entries. Supplementary runs remove spread/slippage but retain fixed sizing and next-open execution. |
| Mother execution feedback | `generate_signals` receives bars, not actual fills/exits. G2 eligibility and base suppression therefore follow a source-close **shadow book**, not actual app/broker stops. A shadow mother may have a different entry/risk/exit in the app, or may not execute there at all. This is an explicit execution-feedback limitation; the strategy does not claim to revive actual broker positions. |
| G2 expiry | Standalone G2 closes at stop-bar index +30 (or dataset end) if SL/TP has not hit. Signal/SL/TP cannot express this timed close. The extra `g2_deadline_bar` records the zero-based stop-bar index +30; the engine ignores it and holds until its supported exit. No opposite signal is invented to approximate the expiry. |
| Position interactions | Standalone simulates the base book independently, then merges separately simulated G2 trades; it asserts no overlaps on the November 8 fixture. App has one shared position, ignores same-direction signals while open, and closes on an opposite signal at next open without opening the reverse immediately. These policies can change trade acceptance and exits on other data. |
| One signal per bar | Standalone lists could represent multiple independent entries. The app frame has one direction/SL/TP slot; if an accepted base and G2 collide, base takes priority; first G2 wins among revivals. This representational fallback is explicit and no collision loses an archived entry on the November 8 fixture (all 83 match). |
| Source swing repaint | **Inherited unchanged**, not a newly causalized E1 model: standalone `find_swings` compresses the entire supplied history and replaces a preceding same-kind swing with a later, more extreme one. That can alter earlier patterns/signals when history is extended. G2 confirmation itself only consults stop/confirmation bars; the entire strategy is not certified invariant under history extension. Fixing E1 this way would change the owner's standalone decision rules. Eleven sampled archived-entry prefixes matched full-history direction/SL/TP; this limited sample does not prove global causality. |
| Lifecycle integration | Registry/class explicitly say observe/disabled. Existing user intake is listed for research and is not added to the automatic runner. The existing strategy-manager defaults unknown keys to `active` and reads the built-in registry; API serializers omit these lifecycle fields. Within the allowed three files, a persisted/visible strategy-manager observe state cannot be wired up. Metadata is not a new scheduler enforcement mechanism. No automatic enabling was performed. |
| Registration allocation | Existing loader assigns magics by alphabetical position. ULTRA-B's appendix reserves its owner-specified first slot before other files, then adds name/observe/disabled/PARTIAL metadata on every load/reload. This intentionally changes alphabetical allocation: the concurrent yellow-line intake follows at 52002. A collision is recorded as a load error rather than allowing duplicate magic. |
| Data/input conventions | App strategy preserves input rows/index/OHLC and assumes chronological, valid bars; backend validates them. Standalone CSV loader sorts timestamps. String/datetime timestamps are normalized to UTC for gates; numeric timestamps mean epoch seconds. Fewer than 28 bars return an empty signal frame, avoiding the source feature builder's minimum-length indexing. No fixture date/row assertions are imposed on general app input. |
| Safety/finalization | All output passes `finalize_signals`, which rejects invalid/nonpositive/wrong-side hard stops. Engine can additionally reject SL/TP invalidated by a next-open gap. Standalone's source-close checks cannot prevent all such later app rejections. |
| PnL/DD definitions | Standalone rounds net per trade and calculates DD on realized exit-ordered equity. App aggregates exact cashflows for metrics and records equity at each bar close, including floating PnL/cost. App DD percentages are those of the engine; absolute DD below is derived from its returned curve including initial balance. A separate realized-PnL DD is provided for context; it uses display-rounded trade PnL. |

Metadata columns on signal rows: `score`, `intended_lot`, `reference_entry` (signal-bar close), `mother_risk`, `signal_kind` (`base`/`g2`), and `g2_deadline_bar` (G2 only). Engine consumes only `signal`, `sl_price`, `tp_price`. No unsupplied tunable parameters or optimization grid were invented.

## Backtest results

All app runs call **`backend.app.backtest.engine.run_backtest`**, full CSV, initial balance 1000U, contract size 100, fixed lot 0.02, commission 0.36U/trade. Primary runs retain the engine's spread=0.30 and slippage=0.05 defaults. DD(U) for app rows is mark-to-market; standalone DD(U) is realized. These definitions and the sizing gap prevent direct performance-equivalence claims.

| Dataset / execution | Trades | Net U | PF | DD U | Win % | Engine DD % | Realized DD U | Avg win U | Avg loss U |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 20261108 standalone assertions (variable lots) | 83 | +1458.27 | 4.760 | 51.29 | 69.9 | — | 51.29 | — | — |
| XAUUSD_M5_fresh_20261108.csv / app defaults | 83 | +1149.11 | 4.2575 | 78.58 | 69.8795 | 5.6029 | 45.86 | 25.89 | -14.11 |
| XAUUSD_M5_fresh_20261123.csv / app defaults | 91 | +1192.03 | 3.8787 | 78.58 | 67.0330 | 5.6029 | 45.86 | 26.33 | -13.80 |

Supplementary backend runs, with spread/slippage both zero; all other settings unchanged:

| Dataset | Trades | Net U | PF | DD U (MTM) | Win % | Engine DD % | Realized DD U |
|---|---:|---:|---:|---:|---:|---:|---:|
| XAUUSD_M5_fresh_20261108.csv | 83 | +1215.51 | 4.6528 | 76.18 | 69.8795 | 5.3674 | 43.46 |
| XAUUSD_M5_fresh_20261123.csv | 91 | +1264.83 | 4.2425 | 76.18 | 67.0330 | 5.3674 | 43.46 |

November 8 source baseline without G2: 74 trades, +1401.67U, PF 4.864, DD 50.49U, win 75.7%. G2 contribution: 9 trades, +56.60U. Combined: 58 TP /25 SL, Calmar 28.43, IS PF 4.381 (66 trades), OOS PF 7.067 (17 trades). The source's complete assertion set, including monthly values, passed. No standalone assertion target is supplied for November 23.

### Data identity

Both CSVs read in place from `/home/hatch/workspace/mt5-trader/data/`; no copying or editing.

- `XAUUSD_M5_fresh_20261108.csv`: 32,964 bars, 2026-05-24 22:00:00+00:00 through 2026-11-06 21:55:00+00:00; SHA-256 `ec7b2dbebd7b1facd32f05f05a6ca61bd8d94546acf1cfed4987fce3707353c4`.
- `XAUUSD_M5_fresh_20261123.csv`: 35,756 bars, 2026-05-24 22:00:00+00:00 through 2026-11-23 01:35:00+00:00; SHA-256 `59b3b41593d51c599c85e928879ab058fe50410be0b62152a9490b91d905d4b1`.

### Reproduce backend tables

Run from the repository root. Setting `PYTHONDONTWRITEBYTECODE=1` keeps verification from creating bytecode artifacts.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 - <<'PYCODE'
from pathlib import Path
import numpy as np
import pandas as pd
from backend.app.strategies.user_registry import create_user_strategy
from backend.app.backtest.engine import run_backtest
for date in ('20261108', '20261123'):
    path = Path('/home/hatch/workspace/mt5-trader/data') / f'XAUUSD_M5_fresh_{date}.csv'
    df = pd.read_csv(path)
    for spread, slippage in ((0.30, 0.05), (0., 0.)):
        r = run_backtest(df, create_user_strategy('ultra_b'),
                         initial_balance=1000., lot=0.02, contract_size=100.,
                         spread_price=spread, slippage_price=slippage,
                         cost_per_trade=0.36)
        curve = np.array([1000.] + r['equity_curve'])
        dd = float(np.max(np.maximum.accumulate(curve) - curve))
        print(date, spread, slippage, r['metrics'],
              'net', round(r['metrics']['final_equity'] - 1000., 2),
              'DD_U', round(dd, 2))
PYCODE
```

## Verification evidence

- Red check before implementation: archived-fixture validation script failed with `AssertionError: missing ULTRA-B port`.
- Green archived-fixture comparison: **83/83** entry timestamps, directions, SL/TP, scores and intended lots match `fixedpro-q1-ULTRA-B-standalone-trades-20261108.csv`; **nine fresh G2** rows. Input frame unchanged; empty and 1/6/14/27-bar frames preserve length/index. Registration and explicit reload retain key/name/magic/observe/disabled metadata.
- Source re-run: imported the archived standalone via `importlib.util`, redirected **only its output path variable** `OUT_CSV` to `/tmp/ultra_b_reference_trades.csv`, then called `main()`. Output: `ALL ASSERTIONS PASSED: ULTRA-B +1458.27U PF 4.760 DD 51.29U 83 笔`. No write to mt5-trader research or archive.
- Boundary checks passed: same-stop-bar G2, next-bar confirmation, midpoint equality rejection, no confirmation yet, >0.18R overshoot rejection /0.18R acceptance, score/risk rejection, short mirror, UTC T-Gate endpoints, score-tier endpoints.
- Compile checks passed for both Python files; all 17 copied source helpers are AST-identical. Timestamp-based T-Gate and G2 adapters were checked separately. PRO health/ER20 boundary checks passed, including ER20=0.35 rejection and NaN warmup acceptance. A synthetic two-high sequence confirmed the documented inherited swing replacement behavior.
- Independent read-only review found no actionable issues; source-rule mapping, limitations and repeated registry reloads were checked.
- Full backend runs above completed on both requested datasets. Trade details were inspected/exported as temporary JSON under `/tmp`, keeping repository writes within the owner's three files.
- Required command: `PYTHONDONTWRITEBYTECODE=1 python3 tests/run_tests.py` → **112/112 tests passed across 8 files; 0 failed** (exit 0).
- Git-based diff/status unavailable: the workspace's `.git` directory is empty/read-only and `git status` reports that this is not a Git repository. Verification used direct source/fixture comparison and explicit allowed paths.

Recommendation: **observe**. Exact archived decisions are reproduced; variable sizing, real execution feedback, G2 timed exit and lifecycle UI integration require wider contract changes before claiming a complete execution port.

## B1 复跑

B1 consumes the strategy's per-signal `intended_lot` sizing hint (the ULTRA-B
frame uses this field name; `requested_lot` is also accepted). A 0.02 lot costs
0.36U and a 0.03 lot costs 0.54U. The requested lots remain within the 0.01–0.03
hard range and the `RiskConfig.max_total_lot` cap. These full-data runs use the
same app execution settings recorded above: next-bar open, spread 0.30, slippage
0.05 per side, contract size 100, initial balance 1000U.

| Dataset | Standalone reference | B1 app trades | B1 net U | B1 PF | B1 DD U (MTM) | Win % | Lots 0.02 / 0.03 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 20261108 | 83 / +1458.27U / PF 4.760 | 83 | +1376.58 | 4.3380 | 90.84 | 69.8795 | 48 / 35 |
| 20261123 | No same-sample standalone assertion | 91 | +1422.89 | 3.9001 | 90.84 | 67.0330 | 53 / 38 |

The November 8 standalone reference remains **83 / +1458.27U / PF 4.760**;
the November 23 row is an app run, not a standalone assertion. Remaining
deviations include source-close versus next-open fills, app spread/slippage and
gap handling, shadow-book eligibility without actual-fill feedback, G2 expiry,
single-position interactions, and differing drawdown/statistical conventions.
Sizing and per-lot commission are now represented; execution parity is still
PARTIAL.
