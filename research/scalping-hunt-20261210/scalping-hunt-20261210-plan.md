# Scalping hunt implementation plan

Owner authorization: 2026-12-10, paper only, local publish package, DO NOT push.

Design: independent research-only modules, no backend trading registration. Ten
public-source rule families share one causal next-open replay with hard SL/TP,
session gates, spread gate, timeout, daily loss breaker and one position at a time.
VWAP and tick-volume modules fail closed when real source volume is unavailable.

- [ ] Test execution with synthetic OHLC: next-open, entry-bar SL, adverse gaps,
  SL-first ambiguity, round-trip costs, spread gate, breaker, MTM drawdown,
  boundary liquidation and prefix invariance. Implement in
  `backend/research/scalping_hunt.py`; tests in `tests/test_scalping_hunt.py`.
- [ ] Audit and hash 35,756 M5 bars and available 85,600 M1 bars read-only from
  mt5-trader. Preserve gaps, reject malformed data. Source timestamps treated as UTC.
- [ ] Freeze rules before results: first 40% initial train, next 20% validation 1,
  next 20% validation 2 (expanding train history), final 20% untouched OOS.
  Baselines first; only train survivors receive five-point one-factor grid.
  Freeze one configuration per family from initial train, never retry OOS.
- [ ] Qualification: train PF>1.1/net>0/40 trades; each validation net>0/PF>1.05/
  20 trades; OOS PF>1.2/net>0/40 trades; at all held-out windows DD<=50,
  opening 30-day trough>=-25, positive calendar-week fraction>=0.6,
  worst week>=-15, and 3x-slippage PF>1/net>0. Nominal account $500,
  0.01 lot (1 oz), daily breaker $10 (gap overshoot possible), no compounding.
- [ ] Run all frozen baselines on both TFs, and selected train-survivor grids;
  export all trials, selected trades, per-bar MTM curves, source manifest and
  ranked report `hunter-reports/scalping-hunt-20261210.md`. M5 primary, M1
  separate supporting experiment, never pool histories or promote across TFs.
- [ ] Register up to three fully qualified M5 survivors only, starting 52012,
  frontend standby paper only, pooled-account SL/TP/breaker, markers/pills/colors.
  If none pass, leave frontend runtime registry unchanged and state none qualified.
- [ ] Review, run full Python/Bun checks, build relative-base frontend, copy
  build to local `publish/`, add research evidence, create SHA256 package manifest
  and archive; no network publish, no push, no live order calls.

Costs: full spread $0.30 plus commission $0.36 per round trip at 0.01 lot;
slippage $0.05/$0.10/$0.15 per side. Spread availability must be disclosed:
historical quote spreads absent, so gate uses the declared constant assumption.
Hard SL/TP measured from next open quote; RR is gross price-distance RR, not net RR.
