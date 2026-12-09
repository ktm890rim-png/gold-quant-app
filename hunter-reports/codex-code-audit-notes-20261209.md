# Codex code audit notes (2026-12-09)

Scope: read-only inspection of `ai_dispatch.py`, `ai_dispatch_v2.py`, `soak_granularity.py`, `soak_stress.py`, `brooks_backtest.py`, the Brooks report, plus a locally run boundary probe. This is a code-path audit, not an independent rerun of strategy results.

## Findings by channel

### Critical: segment labels include outcomes that were unknown at segment end

`ai_dispatch.py:302-333` creates 24-bar segments and `seg_pnl` at lines 315-324 sums complete trades by entry bar only (`s <= ei < e`), regardless of whether exit `xi` is after `e`. The v2 feature builder calls this function unchanged (`ai_dispatch_v2.py:417-420`). v2 then sets `end_time` to the end of the market segment (`ai_dispatch_v2.py:130-135`), and `dispatch_v2` admits a library row when this timestamp is no later than target start (`ai_dispatch_v2.py:142-151`). Thus the timestamp embargo does not embargo late trade exits: a past row can be considered mature while its stored playbook PnL used bars from after its claimed end.

The independent probe is in `codex-code-audit-probes-20261209.json`. It counted at least one cross-segment exit in 111/119 main segments and 431/472 long segments. Across the seven playbook trade streams, 31–77 main segments and 121–275 long segments per stream contain a trade whose entry is inside but exit is on/after the nominal boundary. Long spill reached 478 H1 bars for breakout/SMC. This is broad outcome-label contamination. These counts are unique per strategy stream; they should not be summed as unique segments.

The trade engine itself enters next open after a close signal (`ai_dispatch.py:239-263`), but it checks the current bar's high/low for stops before applying that bar's close signal (`243-259`). A stop hit closes at the stop, then the same close signal can reopen immediately for next open. This sequencing is plausible for close-confirmed entries but needs explicit handling when calculating segment outcomes.

There is also no segment-boundary liquidation: trade PnL is assigned entirely to its entry segment, while the physical position continues across later segment boundaries. Consequently dispatch choices do not actually control the active position or pay switching/forced-close costs. The soak report itself acknowledges the no-forced-close limitation (`soak-granularity-20261209.md:34`).

### Cross-source seed timing

v2 merges all main and long segments (`ai_dispatch_v2.py:425-432`), sorts by stored market segment `end_time`, then filters by target start (`142-151`). For overlapping calendar periods, cross-source evidence from the other quote source can be admitted if its nominal segment ended first; there is no quote-source embargo. That is not inherently temporal lookahead, but source/time overlap plus same underlying market makes it dependent data, and the outcome-maturity bug above makes it direct lookahead when a source segment has unresolved exits. The library JSON note documents only `end_time` eligibility; no source dependence correction is present.

### Pre-segment feature timing

Base fingerprint is calculated at `s-1` (`ai_dispatch.py:327-331`) and the inputs in `fingerprint(m,i)` are rolling values through `i` (`265-297`): cloud, ATR history, MA slope, momentum, range extrema, and timestamp hour. Structural features are explicitly calculated at `start_bar - 1` (`ai_dispatch_v2.py:130-135`); swing fractals require right-side confirmation bars but `swings(m,i)` bounds candidates so the confirming bars are at/before `i` (`ai_dispatch_v2.py:16-29`). BOS/FVG/box/trendline/key-level loops in `structural_feats` terminate at `i` (`31-124`). No feature lookahead found in these paths.

Always-In has no implementation in `ai_dispatch_v2.py`. The later `soak_granularity.py` computes it from `i=start_bar-1`, EMA20 at `i`, and EMA20 at `i-10` (`51-56`, caller at `72`), all pre-segment. `soak_stress.py` uses EMA20 at `i` and `i-5` (`21-29`), also pre-segment. The Brooks report's quoted +Always-In result is not reproducible from the v2 engine file alone; the original exact ablation implementation is absent. Independent later experiment notes report differing definitions/results (`soak-granularity-20261209.md:12-15`; `soak-walkforward-20261209.md:13`). Therefore the specific 2.91/1.50 claim remains unverified by source implementation.

### In-segment outcome attribution

Entry-time attribution is explicit at `ai_dispatch.py:315` and duplicated in `soak_granularity.py:63-77`. It includes trades entered during a target segment but exited after it, as described above. Conversely, positions entered before a segment and closed inside it contribute no PnL to that segment. This makes labels path-dependent and not a clean deployable segment reward. For valid segmented evaluation, either mark-to-market each bar under the chosen policy, or close/attribute positions at the boundary and replay the exact policy with transaction costs.

### Micro-strategy grades and use

v2 grades strategies using the complete long market series and defines the final 30% of that same series as OOS (`ai_dispatch_v2.py:374-390`). It then generates/selects the A/B registry after computing dispatch results (`515-575`). Crucially the dispatch function defaults to only `VERIFIED = [trend, ichimoku, price_action]` (`ai_dispatch_v2.py:13-15`, function signature line 142); none of its v2 evaluation calls passes the selected 175 micro-strategies (`442-480`). The report is right that the 175 pool was not retested; those grades are in-sample-selected on the same long source's trailing portion, though not mechanically contaminating the three-playbook dispatch result.

The grading split is by trade entry bar and can include trades exiting beyond the 70% split (`381-390`), so the trailing OOS label can consume post-split prices. The split is therefore not a strict information boundary. A true walk-forward grade must train/qualify on completed trades before each evaluation date and use explicit embargo/exit maturity.

### Brooks B-grade

`brooks_backtest.py:287-310` grades a playbook only when both main H1 and long H1 trailing 30% OOS stats pass minimum PF/trade count thresholds. This avoids choosing the grade solely from full-sample PF, but the same script tries six named playbooks, cloud gate on/off, plus R=1.5/2.5 neighborhoods (`312-333`), and the B-grade is assigned after inspecting those outcomes. Thus it is a post-selection label, not independent confirmation; the OOS trade entry split also does not embargo a trade that exits after the split (`298-302`). The Brooks report says breakout-pullback cloud-gated B-grade; treat it as a candidate requiring a preregistered forward test, not a validated A/B pool member.

Brooks feature calculations are causal on the signal bar: fractals are confirmed with two bars (`93-102`); breakout-pullback scans future bars only to locate a later signal after the breakout (`218-244`), then execution enters after that signal (`255-285`). That scanning is not lookahead for the emitted signal because the setup signal is timestamped at the later pullback confirmation bar. I found no obvious execution-time future read in this path.

### Selection bias / main-sample playbook provenance

The seven playbook definitions are present in `ai_dispatch.py:125-237`; the optimization provenance reports say they were assessed/selected using the main sample. The main series is consequently development data. v2 chooses features and cash gate by evaluating candidate sets on both main and long outcomes (`ai_dispatch_v2.py:449-480`), so long data is also consumed by selection; it cannot simultaneously be called untouched validation. Later soak files provide useful split summaries, but their configuration was pre-registered only after this selection and their labels still inherit segment-outcome leakage. Reported corrected inflation cannot be inferred from code or a candidate count alone; a nested historical split and a family-wise null simulation are needed.

### Normalization / thresholds

At each target, feature means and standard deviations are calculated only from the eligible library rows (`ai_dispatch_v2.py:152-157`), so no global future fit is present there. Constant columns get sd=1. Feature identity and candidate threshold choices, K=10, score direction, cash thresholds, Top2, and final feature set were selected after comparing outcomes in `main()` (`449-480`). These are research-selection degrees of freedom even though the per-decision normalization is causal. Base indicator periods and thresholds are fixed in source (`ai_dispatch.py:47-124`, `125-237`); their provenance is historical optimization, not learned normalization.

## Data-validation caveat

A direct row scan found both files monotonic, no duplicate timestamps, and all OHLC rows satisfying `high >= max(open,close)`, `low <= min(open,close)`, and `high >= low`. Main M5 contains 130 gaps >10 minutes (market closures/session gaps). Long H1 contains 123 gaps >2 hours and a final row at `2026-10-16 06:10:59` with flat OHLC 4194.0. It passes simple OHLC inequalities but is temporally malformed and should be dropped before hourly resampling.

The current segment builder ends its last segment at `n-24` (`ai_dispatch.py:311`); the malformed final bar at index 11462 is outside all segment intervals and should not enter a segment reward. However it is included in the full market arrays used to compute indicators, and could affect the indicator state only at the end of the array; no segment starts after the last scored segment. The main/long dataset loaders do not validate or drop malformed timestamps (`ai_dispatch.py:23-45`).

## Bottom line for reruns

A valid independent reproduction must repair outcome maturity and segment-position accounting first. Re-running the existing `main()` can check arithmetic reproduction of reported values, but cannot establish a blind test because the stored labels leak exits across segment ends and the configuration was selected using both datasets. Preserve original v2; perform corrected experiments only in new files under `hunter-reports/`.
