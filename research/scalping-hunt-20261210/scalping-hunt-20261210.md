# Gold scalping hunt — 2026-12-10

**Paper research only. No push.**

Decision: 0 M5 candidates qualify. **None qualified; no 52012+ modules registered.**

All 14 non-volume baseline experiments (seven families × two timeframes) lost money in initial training. Consequently **no optimization survivor existed**: 20 baseline trials were recorded, with no extra parameter grids run. The six volume-dependent experiments are blocked for missing data. No OOS result was used to rescue a failed training baseline. The best M5 OOS PF is NY momentum, approximately 1.02, falling below 1 at 3× slippage; it fails the required PF>1.2 and curve gates.

## Data and provenance

Read-only mt5-trader CSV snapshots, not a fresh broker download on December 10. M5 is the required primary sample; M1 is an independent supporting experiment with a different date range. They overlap and are not independent replication. Times carry/are interpreted as UTC; broker timezone mapping and London/NY DST are not verified. Fixed UTC windows are session proxies, not exchange calendars. No news filter.

- M5: 35756 bars, 2026-05-24 22:00:00+00:00 → 2026-11-23 01:35:00+00:00; positive-volume bars 0; gaps 130, off-grid 0. SHA256 `59b3b41593d51c599c85e928879ab058fe50410be0b62152a9490b91d905d4b1`.
- M1: 85600 bars, 2026-08-14 19:19:00+00:00 → 2026-11-11 02:50:00+00:00; positive-volume bars 0; gaps 64, off-grid 0. SHA256 `8a9aa26bb411b2bcbf5f881c541da2d63886387983f1c32cba81af1f2866a079`.

**Missing volume:** M5 volume is zero throughout; M1 volume is absent. VWAP mean-reversion, VWAP breakout and tick-volume spike are implemented but fail closed, with zero trades and no fabricated VWAP/TWAP/volume proxy. No historical bid/ask spreads are supplied, so the $0.50 spread gate is exercised against the assumed $0.30 spread. This is a cost-model experiment, not a tick-level execution validation.

## Frozen protocol and costs

First 40% train; 40–60% WF1; 60–80% WF2; final 20% OOS. All windows start flat and liquidate at their own final close. Indicators use preceding history. Signals use only closed bars, enter next open, reject stale signals across gaps, and apply session gate at entry. Hold at most 30 minutes; if a gap skips expiry, exit at the first available open before testing that bar’s extremes. Hard SL and TP, SL wins if both touched, adverse SL gaps fill at open; targets receive no favorable gap improvement. One position per candidate, 0.01 lot = 1 oz, nominal $500, no compounding.

Full spread $0.30 + commission $0.36 + $0.05 per side slippage = **$0.76 round trip**. At 2×/3× slippage: $0.86/$0.96. Stop and target distances anchor to the next-open reference quote; fills/PnL include the full adverse round-trip cost. Gross RR is TP distance / SL distance and is not cost-adjusted. All baselines use 1 ATR SL, 1.5R TP. Train survivors alone receive the five-point grid: (SL ATR, gross RR) `(1,1.5),(.8,1.5),(1.2,1.5),(1,1),(1,2)`. Initial-training net/DD selects a configuration; both subsequent validation windows must accept it. No OOS retries. WF2 has expanded historical context but does not retune parameters.

Predeclared limits (research assumptions for the owner’s qualitative standard): train PF>1.1/net>0/≥40 trades/DD≤$50/opening trough≥−$25; both WF windows PF>1.05/net>0/≥20 trades; OOS PF>1.2/net>0/≥40 trades. Every held-out window DD≤$50, first 30 calendar days trough≥−$25, ≥60% positive calendar weeks (including partial and flat weeks), worst week≥−$15; all three held-out windows remain profitable/PF>1 at 3× slippage. The intrabar daily breaker is $10 from day-start equity; gaps/costs can overshoot. DD uses adverse intrabar marks and close-equity high water, including reserved exit costs. These thresholds are frozen before results, not claimed as owner-provided numeric limits.

## Ranked results

Descriptive ranking by qualification, then OOS PF; it does not select parameters. A high OOS PF alone cannot override train/WF/curve/sample rejection. No-trade PF is 0; undefined no-loss PF is shown as n/a and never accepted.

|Rank|TF|Candidate|Gross RR|SL ATR|Train net|WF1 PF|WF2 PF|OOS trades|OOS net|OOS PF 1× / 2× / 3×|OOS DD|Opening trough|Positive weeks|Decision|
|--:|:--:|---|--:|--:|--:|--:|--:|--:|--:|---|--:|--:|--:|---|
|1|M5|ny_momentum|1.5:1|1.0|-132.40|0.71|0.51|57|3.35|1.02 / 0.99 / 0.97|57.13|-9.67|43%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|2|M5|rsi_bb|1.5:1|1.0|-37.52|0.68|0.58|74|-1.06|0.99 / 0.97 / 0.92|52.53|-3.35|57%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|3|M5|liquidity_sweep|1.5:1|1.0|-51.27|0.33|0.52|70|-38.24|0.78 / 0.76 / 0.72|67.81|-23.13|29%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|4|M1|rsi_bb|1.5:1|1.0|-157.32|0.26|0.44|117|-57.34|0.70 / 0.63 / 0.59|69.73|-69.73|0%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|5|M5|ema_cross|1.5:1|1.0|-102.91|0.49|0.72|89|-86.15|0.64 / 0.61 / 0.57|129.38|-95.53|29%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|6|M5|london_momentum|1.5:1|1.0|-107.34|0.48|0.47|54|-47.09|0.63 / 0.61 / 0.58|54.63|-48.95|14%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|7|M5|asian_breakout|1.5:1|1.0|-87.64|0.75|0.51|13|-13.29|0.63 / 0.60 / 0.46|32.10|-31.32|14%|initial train rejected; no optimization; WF1 profitability; WF1 trade count; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS trade count; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|8|M5|ema_ribbon|1.5:1|1.0|-309.68|0.71|0.78|121|-122.53|0.62 / 0.61 / 0.58|139.31|-99.35|29%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|9|M1|ny_momentum|1.5:1|1.0|-151.58|0.51|0.51|97|-90.07|0.52 / 0.51 / 0.44|98.67|-90.07|0%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|10|M1|liquidity_sweep|1.5:1|1.0|-164.16|0.45|0.42|135|-89.56|0.52 / 0.48 / 0.44|89.56|-89.56|0%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|11|M1|ema_ribbon|1.5:1|1.0|-230.96|0.36|0.36|178|-129.65|0.47 / 0.44 / 0.42|130.92|-129.65|0%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|12|M1|ema_cross|1.5:1|1.0|-238.84|0.51|0.51|136|-118.05|0.43 / 0.39 / 0.37|120.04|-118.05|0%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|13|M1|london_momentum|1.5:1|1.0|-193.81|0.53|0.32|119|-103.18|0.38 / 0.34 / 0.30|103.18|-103.18|0%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 DD/opening loss; WF2 curve consistency; OOS profitability; OOS DD/opening loss; OOS curve consistency; 3x slippage; WF 3x slippage|
|14|M1|asian_breakout|1.5:1|1.0|-45.47|0.57|0.46|16|-17.59|0.34 / 0.31 / 0.16|21.68|-21.68|25%|initial train rejected; no optimization; WF1 profitability; WF1 DD/opening loss; WF1 curve consistency; WF2 profitability; WF2 trade count; WF2 curve consistency; OOS profitability; OOS trade count; OOS curve consistency; 3x slippage; WF 3x slippage|
|15|M5|vwap_revert|1.5:1|1.0|0.00|0.00|0.00|0|0.00|0.00 / 0.00 / 0.00|0.00|0.00|0%|missing actual volume; ineligible; initial train rejected; no optimization; WF1 profitability; WF1 trade count; WF1 curve consistency; WF2 profitability; WF2 trade count; WF2 curve consistency; OOS profitability; OOS trade count; OOS curve consistency; 3x slippage; WF 3x slippage|
|16|M5|vwap_breakout|1.5:1|1.0|0.00|0.00|0.00|0|0.00|0.00 / 0.00 / 0.00|0.00|0.00|0%|missing actual volume; ineligible; initial train rejected; no optimization; WF1 profitability; WF1 trade count; WF1 curve consistency; WF2 profitability; WF2 trade count; WF2 curve consistency; OOS profitability; OOS trade count; OOS curve consistency; 3x slippage; WF 3x slippage|
|17|M5|tick_spike|1.5:1|1.0|0.00|0.00|0.00|0|0.00|0.00 / 0.00 / 0.00|0.00|0.00|0%|missing actual volume; ineligible; initial train rejected; no optimization; WF1 profitability; WF1 trade count; WF1 curve consistency; WF2 profitability; WF2 trade count; WF2 curve consistency; OOS profitability; OOS trade count; OOS curve consistency; 3x slippage; WF 3x slippage|
|18|M1|vwap_revert|1.5:1|1.0|0.00|0.00|0.00|0|0.00|0.00 / 0.00 / 0.00|0.00|0.00|0%|missing actual volume; ineligible; initial train rejected; no optimization; WF1 profitability; WF1 trade count; WF1 curve consistency; WF2 profitability; WF2 trade count; WF2 curve consistency; OOS profitability; OOS trade count; OOS curve consistency; 3x slippage; WF 3x slippage|
|19|M1|vwap_breakout|1.5:1|1.0|0.00|0.00|0.00|0|0.00|0.00 / 0.00 / 0.00|0.00|0.00|0%|missing actual volume; ineligible; initial train rejected; no optimization; WF1 profitability; WF1 trade count; WF1 curve consistency; WF2 profitability; WF2 trade count; WF2 curve consistency; OOS profitability; OOS trade count; OOS curve consistency; 3x slippage; WF 3x slippage|
|20|M1|tick_spike|1.5:1|1.0|0.00|0.00|0.00|0|0.00|0.00 / 0.00 / 0.00|0.00|0.00|0%|missing actual volume; ineligible; initial train rejected; no optimization; WF1 profitability; WF1 trade count; WF1 curve consistency; WF2 profitability; WF2 trade count; WF2 curve consistency; OOS profitability; OOS trade count; OOS curve consistency; 3x slippage; WF 3x slippage|

## Implemented modules and sessions

|Family|Mechanical rule|UTC entry hours|
|---|---|---|
|ema_ribbon|EMA 5/8/13/21/34/55 ordered ribbon, EMA13 touch and EMA8 recross|07:00–17:00|
|ema_cross|EMA8/21 crossover with EMA55 directional filter|07:00–17:00|
|vwap_revert|UTC-day tick-weighted typical-price VWAP, 1.5 ATR stretch and reversal body|07:00–17:00|
|vwap_breakout|UTC-day VWAP cross with EMA21 slope and 1.2x prior tick volume|07:00–17:00|
|rsi_bb|RSI14 extreme (<35/>65), reentry into prior/current BB20 +/-2 sigma|00:00–07:00|
|asian_breakout|Close crosses completed same-day 00:00-06:00 UTC Asian range|07:00–10:00|
|london_momentum|07:00-11:00 UTC, 10-bar breakout, body>=65%, range>=1.2 ATR|07:00–11:00|
|ny_momentum|13:00-17:00 UTC, 10-bar breakout, body>=65%, range>=1.2 ATR|13:00–17:00|
|liquidity_sweep|Prior 20-bar high/low swept, close returns inside with >=45% rejection wick|07:00–17:00|
|tick_spike|Tick volume>1.8x previous20 mean, 10-bar breakout and EMA21 alignment|07:00–17:00|

## Public sources

Source concepts were read from public search excerpts on 2026-12-10. All signal thresholds, stops and filters are original explicit research hypotheses; these sources do not establish profitable XAUUSD results. No cracked EA, binary or paid source was used.

- [EMA ribbon](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/moving-average-ribbon)
- [VWAP](https://www.babypips.com/forexpedia/vwap)
- [Bollinger Bands / RSI](https://www.babypips.com/learn/forex/bollinger-bands)
- [RSI](https://www.babypips.com/learn/forex/relative-strength-index)
- [Session breakout](https://www.babypips.com/learn/forex/how-to-trade-breakouts)
- [London session](https://www.babypips.com/learn/forex/london-session)
- [Sweep concept (public article only; no linked product used)](https://www.mql5.com/en/blogs/post/780138)
- [Tick volume limitations](https://www.mql5.com/en/blogs/post/779009)

## Reproduction and artifacts

`python3 backend/research/scalping_hunt.py` regenerates the evidence from the read-only source files. `scalping-hunt-20261210.json` contains source hashes, exact split times, every grid trial, per-window metrics, weekly returns and cost stresses. The sibling `scalping-hunt-20261210/` directory contains selected-config WF1/WF2/OOS trade ledgers and per-bar close/adverse MTM curves. Windows each restart at $500; do not concatenate the raw equity values as a single funded account.

No pooled portfolio is claimed from these stand-alone candidate trials. Registration is conditional on all gates; absent qualifiers there are no standby scalping modules, markers, pills or colors to activate. Existing frontend modules and live/backend registries are untouched by this research runner. Local publish packaging includes the report and evidence; it is not a remote deployment. Verification and package inventory are recorded in `scalping-hunt-20261210-qa.md`.
