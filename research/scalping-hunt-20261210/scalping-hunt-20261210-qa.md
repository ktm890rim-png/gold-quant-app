# Scalping hunt verification — 2026-12-10

Outcome: no strategy qualifies. No 52012+ module, frontend trading registration,
backend registration, or live order path was added. Work remains local; no push
or remote publication was attempted. Existing frontend UI is rebuilt as-is.

Verification:

- Nine focused scalping tests pass: exact next-open costs, SL-first entry bar,
  adverse gaps, spread gate, nonpositive stop denial, session-independent replay
  boundaries, daily breaker, intrabar MTM, 3× costs, causal signal prefixes,
  volume denial, expired timeout across gaps, and required-M5 absence.
- Full Python runner: 177/177 passed, zero failures across 15 files.
  An earlier run had six failures because a separate `multi_type_hunt.py` was
  absent while its tests were already present; the subsequent complete run is
  green. No unrelated tests were skipped or removed.
- Bun: 165 passed, zero failures across 40 files, 13,838 assertions.
- `npm run build -- --base=./`: TypeScript check and Vite production build
  succeeded. Vite reports the existing mixed static/dynamic Bitget import
  warning; it does not prevent bundling.
- Artifact audit: 20 baseline rows/trials, 60 held-out windows, 40 CSV exports;
  trade counts, hard SL/TP direction, price/cost PnL, last equity, net PnL,
  weekly changes, and fold boundaries reconcile. Source, implementation and
  protocol SHA256 match the generated manifest. No survivor grids were run.
- Independent read-only review found two edge cases; regression tests failed
  first, then passed after fixes: gap-expired timeout now closes at the first
  observed open; missing required M5 now raises instead of declaring completion.
  Follow-up review reconciled PF/DD/equity and found no new blocking findings.

Deliverables:

- `hunter-reports/scalping-hunt-20261210.md`: ranked decision and limitations.
- `hunter-reports/scalping-hunt-20261210.json`: metrics, grid record, weekly
  returns, source hashes, exact splits, cost sensitivity and registration result.
- `hunter-reports/scalping-hunt-20261210/`: WF1/WF2/OOS trades and MTM exports.
- `backend/research/scalping_hunt.py`: ten standalone research rule families.
- `tests/test_scalping_hunt.py`: execution/causality/safety regressions.
- `reports/scalping-hunt-20261210/`: test/build logs, publish manifest and archive.
- `publish/research/scalping-hunt-20261210/`: locally packaged research evidence
  alongside the existing production frontend. No remote deployment.

Package: `reports/scalping-hunt-20261210/publish.tar.gz`; inventory:
`reports/scalping-hunt-20261210/bundle.json`. The archive contains the frontend
snapshot and this hunt's evidence/source/tests, not the read-only raw market data.
Verify each file against `SHA256SUMS.json` inside the archive.

Research limits remain: no real tick-volume or historical spread observations,
fixed UTC session proxies, overlapping M1/M5 samples, no tick-path fill proof,
and no profitable strategy found. No browser visual QA is claimed because the
hunt adds no frontend runtime module or visual component.
