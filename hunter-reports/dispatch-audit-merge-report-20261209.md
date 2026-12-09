# Dispatch audit merge — 2026-12-09

Implemented locally for PAPER / DRY_RUN. No order requests, live-gate edits, publishing, commits, or Git push. The library and decision engine changes are in place. **The minimum kill-latch duration is implemented/tested as an engine helper but is NOT yet wired into the running sim because `dispatch/runtime.ts` is explicitly owned by the feed job. Luna must apply the wiring below before claiming the complete kill design is active.** Full production build and browser screenshots remain Luna's step.

## Library rebuild

`python3 frontend-app/scripts/build_dispatch_data.py` reads the original main M5 CSV and long H1 CSV from `ai_dispatch.py` DATA_* paths. It calls `ai_dispatch_v3.build_segments` and its segment replay directly, retains original v2 as immutable provenance, and writes a new audited v3 archive plus frontend library. It asserts every old/new source/start/end identity and every base fingerprint value. Input SHA256s, row/rejection counts, units and decision configuration are recorded in `dispatch-label-deltas-20261209.json`.

- Main: 2,981 aggregated H1 bars, 119 segments.
- Long: 11,462 H1 bars, 472 segments. The malformed 2026-10-16 06:10:59 bar is rejected (one rejected row).
- All 591 segment boundaries and fingerprints are preserved. These are 24 observed H1 bars, including original session gaps, not newly calendar-aligned boundaries.
- Every segment begins flat; uses close signals / next open, 2ATR stops and forced final-close liquidation. Only its closed replay PnL enters the label. No future next-segment opening price enters the label.
- All dollars are raw **0.02-lot** engine units: $2 per price point, $0.96 round-trip cost ($0.36 fee + $0.30 spread × 2). No report-style 0.5 scaling. Trend is the half/half MA50 + TS72 result. Cash is zero.

| Source | Segments with magnitude change | Segments with ≥1 sign change | Changed playbook cells | Sign-changed cells | Sum absolute cell delta | Largest cell delta |
|---|---:|---:|---:|---:|---:|---:|
| main_M5_H1 | 119 / 119 | 113 / 119 | 690 | 404 | $57,765.32 | $1,001.38 |
| long_H1 | 472 / 472 | 446 / 472 | 2,758 | 1,532 | $190,171.69 | $1,349.43 |
| Total | 591 / 591 | 559 / 591 | 3,448 | 1,936 | $247,937.01 | $1,349.43 |

Cells compare the seven exported playbooks, including cash (cash never changes); sign changes include transitions to/from zero. Magnitude-change tolerance is 1e-6 dollars against the stored v2 archive. These deltas include the flat-start/final-close accounting change, not just removing late exits. They are diagnostics, not portfolio returns; correlated playbook deltas must not be interpreted as earned dollars. The JSON includes per-playbook counts and signed as well as absolute delta sums.

## Fingerprint and provisional configuration

Dispatch now uses exactly the original ten `ai_dispatch.py.FEATS`: cloud_dir, cloud_thick_atr, dist_cloud_atr, adx, atr_pct, rsi, ma_slope_atr, mom72_atr, mom24_atr, range_pos48. Structural/swing/key-level/Always-In features and their EMA-only computation were removed from dispatch engine and generated library/fixtures. Original research v2 and v3 experiment alternatives remain research provenance, not enabled dispatch features.

Eligible history is still `end_time <= target.start_time`, minimum 30 rows, with eligible-pool population standard deviations. K=10, Euclidean distance, inverse weight 1/(1+d). Per playbook, score = 0.8 × weighted-neighbor mean + 0.2 × arithmetic mean of that playbook across all eligible rows. If best score <=0, cash. Otherwise take the first **two ranked playbooks, including a negative second member**, equally weighted, as Python v3 does. All-lose consensus is retained solely as a UI diagnostic, not a gate. Playbooks remain trend / ichimoku / price_action.

Labels in engine reason strings, library metadata and Dispatch page identify this as a **provisional research baseline**, selected from 38 IS configurations, with reverse-nested PF0.97 collapse and no superiority claim. Registry core110 remains metadata, not a newly validated expert selector.

One explicit reference correction was needed for cross-language reproducibility: `ai_dispatch_v3.py` now uses `np.argsort(d, kind="stable")`, preserving chronological eligible-pool order at exact distance ties, matching JS stable sorting. Review demonstrated that NumPy's old unspecified/unstable tie order could change Top2 membership. A red/green tied-boundary fixture captures this. No original 565 fixture choices/scores changed; the 566th fixture declares the tie contract. Playbook score ties retain original trend / ichimoku / price_action order.

Base-feature parity also fixes zero-range edge cases: Python skips ADX updates when the trailing TR sum is zero and excludes zero ATRs from the percentile history; TS now does likewise.

## Exact kill criteria and paper calibration

Frozen `KILL` constants are now: module budget $500; R = 1% of initial module budget = **$5**, independent of changing equity, trade size or realized returns; window=30; two windows/minSegments=60; underperformance=$300; absolute portfolio drawdown cap=$50 (10% of initial budget); minimum latch=30 new completed segments. These are explicit paper calibrations, not optimized thresholds or a claim of owner-approved live risk sizing.

`killReason` accepts an initial equity point followed ONLY by completed-segment closing equity points. At completed counts 60, 90, 120, ... since the review epoch, compare the last two consecutive, non-overlapping 30-segment windows. For each window:

`paired net = (dispatch_end - dispatch_start) - (fixed_end - fixed_start)`.

Degrade if **both** paired nets are <= -$300 (30 decisions × 2 × $5). This cannot trigger from a single bad window or from overlapping-window repeats. Fixed is the existing actually observed **fixed round-3 paper portfolio**, not an invented meta3 equity series. This retains the authorized current comparator; the original audit prose named meta3, so comparator identity is made explicit rather than relabelled.

Independently, at every segment close, degrade if dispatch's peak-to-trough equity drawdown since the review epoch **exceeds $50**, regardless of fixed's drawdown. It is an absolute dispatch cap, not a drawdown-gap test. Equality at exactly $50 does not breach. It does not wait for 30 segments. Drawdown uses completed equity observations only, so intrasegment excursions are not visible to this particular test.

`advanceKillLatch` returns and preserves `{reason,trippedAt}`; later recovery cannot clear it. `canResetKill` permits reset only with explicit external/manual review and >=30 new completed segments after `trippedAt`; elapsed wall time or recovered PnL alone cannot reset. After an authorized reset, the evaluation epoch starts at the current closing equity point; historical observations remain retained for display.

**With 24h segments, the paired comparison is slow: first adverse window ~30 days, confirmed two-window trigger ~60 days; a latch lasts at least another ~30 completed days. Missing/sparse observations can extend calendar time.** The cap branch can act sooner but only at segment close. Existing per-module $15 daily breaker / hard stops remain the faster controls. A separately specified intraday absolute-loss or feed/data-health guard is warranted for prospective consideration; no new supplementary guard was silently added.

## Required Luna wiring (forbidden files untouched)

1. **`frontend-app/src/Strategy/dispatch/runtime.ts` imports/state:** import `advanceKillLatch`, `canResetKill`, `FEATURES`. Add persisted `killTripAt:number|null` (absolute completed-segment index) alongside existing UI-facing `killed:string` and `killAt:number` (evaluation epoch index). Validate integer indices, bounds, and latch consistency on restore. Keep existing UI alarm string, new-entry-only degradation, position exits, fixed behavior and daily risk controls.
2. **At the current boundary equity append / killReason call:** after module positions have closed and the completed point is appended, compute `next = advanceKillLatch({reason:state.killed, trippedAt:state.killTripAt===null ? null : state.killTripAt-state.killAt}, state.curve.slice(state.killAt))`. On a new trip, assign `state.killed=next.reason; state.killTripAt=state.killAt+next.trippedAt!`, log and persist. While latched, do not overwrite the original trip index. Evaluate nowhere else.
3. **`resetKillSwitch` (currently clears immediately):** require an explicit review acknowledgement; call `canResetKill({reason:state.killed,trippedAt:state.killTripAt},state.curve.length-1,externalReviewAcknowledged)` and refuse/log if false. On true only: clear reason/trip index, set `killAt=curve.length-1`, persist and log reviewer/reset reason. Update page button status/disabled state and explicit review acknowledgement after wiring; the page's current handler remains unchanged because this run only edits its labels. The current unguarded runtime reset is NOT compliant until this is applied.
4. **Research-state provenance / old local labels:** add library/config/label-version fields matching `segment-censored-v3-base-20261209`. Do not reuse pre-merge `appended` rows (old first-open/gap-aware labels) with the new censored archive. At a version transition start a new research evaluation epoch, empty legacy appended outcomes and curves for the new epoch (archive old data for export if desired), and restrict frozen fingerprints/accepted imported rows to `FEATURES`. Preserve paper balances, active positions, bars, hard stops, controls/cooldowns and any existing kill latch; never use a blanket paper account reset. If restoring an old latch with no trip index, conservatively begin its 30-new-completion review hold at migration. Perform transition at a completed boundary so an existing segment is not relabelled mid-decision. This avoids mixing archived units/label semantics or presenting old decisions as v3.
5. **Local export note:** replace `end_time is actual final available open` and schema v1 with versioned metadata: outcomes close at last in-segment H1 close; `end_time` can conservatively remain the actual boundary observation timestamp. State fees/raw .02 units/config hash and coverage. Old `nextOpen` fourth argument is accepted by `simulateSegment` for call compatibility but intentionally ignored.
6. **Feed provenance:** current runtime source string still says `live_gold_api_UTC_boundary`; feed job should replace it with actual source id (Bitget) and include label/config version, not silently describe new-feed data as old gold-api data. Dispatch page's feed label also remains feed-job territory.
7. Add runtime persistence/reload/reset integration tests covering early reset refusal at +29 segments, explicit-review-only reset at +30, no auto recovery, restored trip index, and safe old-label migration. Run full build and screenshots after both jobs land.

## Verification and limitations

- Final targeted Bun dispatch/engine/render: **20 pass / 0 fail**, 13,132 assertions, 3 files. Exact Top2/cash decisions for **566 fixtures** (565 archived/controlled references plus one distance-tie case); score parity to 9 decimal places. All ten base features and seven signal streams checked on **600** real-seed bars; seven-playbook segment PnL to 8 decimal places on five replay windows.
- Final generator reproducibility: **8/8 generated files byte-identical** after a second full rebuild. Forbidden-file snapshot hashes unchanged.
- Python new audit tests: 4/4 pass. They independently recompute every stored PnL from both CSVs, assert base fingerprints/identities, check frontend/archive identity and post-segment-price immunity. Existing backend Python suite: **145/145 pass** across 11 files; disabled observer pins need no changes.
- Full Bun run before final tie-edge additions: **82 pass / 1 fail**, 22 files. Only failure `frontend-app/src/services/liveQuotes.test.ts:22`: expected status `disconnected`, got `stale`. This belongs to parallel feed semantics; no feed file or test was edited to chase it.
- `Dispatch.tsx` mtime was 2026-12-09 05:07:57 before this run, unchanged by the feed job at check; only labels were edited under the user's conditional exception. No routing, feed logic, callbacks, sizing or live gating was edited there.
- Forbidden-file SHA256s were snapshotted and checked (quotes.ts, chartHistory.ts, DualPrice.tsx, App.tsx, liveRuntime.ts, dispatch/runtime.ts); no differences at verification. This sandbox has an empty read-only `.git`, so no usable git diff/commit is available; own edits are enumerated below.
- No full build or screenshot claim: owner explicitly assigns them to Luna.
- **Inherited v3 replay nuance:** its loop checks stop/close signals through `end-2`, then force-closes at `end-1` close, without a separate final-bar high/low stop check. The TS replay intentionally matches this exact reference, and does not silently repair/re-optimize the audited labels. A stricter final-bar-stop replay would be a distinct library version requiring new audit results. Actual paper positions still use runtime hard-stop management/actual quotes and boundary exits; their realized PnL is not claimed to equal counterfactual OHLC labels.

## Own files written

- `hunter-reports/ai_dispatch_v3.py` — stable distance tie order only.
- `hunter-reports/experience-library-v3-20261209.json` — new full censored library; original v2 archive untouched.
- `hunter-reports/dispatch-label-deltas-20261209.json` — input hashes, units, label and per-source/playbook delta stats.
- `hunter-reports/test_dispatch_audit_merge.py` — Python integrity/replay tests.
- `hunter-reports/dispatch-audit-merge-plan-20261209.md`, this report.
- `frontend-app/scripts/build_dispatch_data.py` — reproducible rebuild and fixtures.
- `frontend-app/src/Strategy/dispatch/engine.ts` — base-only fingerprint, v3 decision, censored replay, kill constants/evaluator/latch/reset eligibility helpers.
- `frontend-app/src/Strategy/dispatch/data/{experience,registry,seed}.json` — generator output (registry/seed content retained except deterministic trailing newline).
- `frontend-app/tests/fixtures/dispatch-{parity,market-parity,segment-parity}.json` — v3 decisions, 600 real-seed feature/signal reference bars, five segment replay windows.
- `frontend-app/tests/dispatch.test.ts`, `frontend-app/tests/dispatch-audit.test.ts` — updated parity and new behavioral regression tests.
- `frontend-app/src/pages/Dispatch.tsx` — labels only, as allowed after mtime check.

No backend pins, live gate, forbidden feed/runtime/chart files, package dependencies or build artifacts were edited by this run. Deviations/deferred work are explicitly listed above: runtime latch/provenance migration, feed provenance wording, build/screenshots; stable NumPy tie rule; inherited final-bar-stop behavior; fixed comparator remains round-3.
