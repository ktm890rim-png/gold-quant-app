# AI Dispatch v2 independent audit and v3 experiments (2026-12-09)

## Scope and verdict

I independently ran the original v2 engine, inspected its result path and related Brooks/optimization artifacts, then ran a new segment-censored replay in `ai_dispatch_v3.py`. All monetary results below are actually run here and scaled to 0.01-lot equivalent; PF is unchanged by scaling. Original `ai_dispatch_v2.py` remains untouched. No sim/app/live-gate integration or publishing was performed.

**Verdict: the headline v2 metrics reproduce arithmetically under the original implementation, but they are not a valid blind-test estimate.** The experience filter checks nominal segment end, while the segment reward includes full trades whose exits occur after that time. This contaminates both library labels and scored target-segment outcomes. Also, feature/gate selection used both main and long results. Once each replay segment is forced flat at its last close and the malformed H1 tail row is removed, v2's selected structural + consensus configuration does not survive. The first half of main can select a useful low-dimensional alternative, but the reverse split collapses; no feature addition survives as a general improvement.

## Data validation

The independent row scan covered the requested files:

| File | Rows | Duplicate timestamps | Invalid OHLC | Non-monotonic | Session gaps | Special handling |
|---|---:|---:|---:|---:|---:|---|
| `XAUUSD_M5_fresh_20261123.csv` | 35,756 | 0 | 0 | 0 | 130 gaps >10 minutes | Kept valid rows; gaps are market/session closures, not filled synthetically. |
| `XAUUSD_H1.csv` | 11,463 | 0 | 0 | 0 | 123 gaps >2 hours | Removed the last row at 2026-10-16 06:10:59 UTC. It has flat OHLC 4194 and an off-hour timestamp. |

The removed bar is after the last complete scored H1 segment (last scored interval ends 2026-10-15 16:00 UTC), so it touches no segment reward or target feature in this replay. The v2 loader accepted it into the market arrays, but the segment builder never creates a later segment using its state. The v3 loader records the rejection explicitly. Main H1 built by M5 aggregation contains 2,981 bars; clean long H1 contains 11,462.

## Independent baseline rerun: original v2 arithmetic

Running `python3 hunter-reports/ai_dispatch_v2.py` produced:

| Claim | Main rerun | Long rerun | Verdict |
|---|---:|---:|---|
| v2 selected feature + consensus, PF / net / max DD | PF 2.52 / +885.5 / -192.8 | PF 1.19 / +792.7 / -776.0 | **False as a combined report claim**; my output differs from report 2.48 / +841 / -92 and 1.46 / +2,118 / -852. Candidate/config drift or artifact state is not fully attributable from the report. |
| Fixed round-3 PF | 2.16 | 1.52 | PF confirms; rerun net +1,628.2 / +4,072.4 and DD -429.4 / -1,667.1 differ sharply from report amounts. |
| Fixed meta3 PF | 2.02 | 1.37 | PF confirms; rerun net +1,461.4 / +3,146.6 and DD -303.5 / -1,501.9. |
| Main v1 reproduction PF | 1.86 | — | PF confirms; accuracy 16.9%, not the v2 headline. |
| v2 accuracy | 15.7% | 13.3% | Headline 20.2% / 16.3% did not reproduce in this invocation. |

The critical comparison is not which run matches the report more closely: the original label construction is invalid for a segment-wise blind test, as explained below. Large net/DD differences also expose a reporting-scale inconsistency. Engine PnL is computed at 0.02 lot, while report prose says 0.01-lot equivalent; halving amounts cannot reconcile every fixed-combo difference. Do not use those old dollar totals for risk sizing.

## Look-ahead and contamination findings

| Channel | Finding | Evidence |
|---|---|---|
| Segment end embargo | **Fails.** `seg_pnl` assigns complete PnL by entry index only, even when exit is later than segment end. `end_time` still names the market segment end, and `dispatch_v2` admits it as mature. | `ai_dispatch.py:302-333`, especially 315-324; inherited by `ai_dispatch_v2.py:417-420`; timestamp set at `ai_dispatch_v2.py:130-135`, filter at 142-151. Independent probe: >=1 crossing exit in 111/119 main and 431/472 long segments. For each strategy stream, 31–77 main and 121–275 long segments were affected; breakout/SMC exits could spill 478 H1 bars. |
| Cross-source seeding | Calendar embargo exists but cannot repair immature labels. Main and long observations overlap in time and are different quote sources for the same underlying asset, so they are dependent observations even where nominal timestamps precede the target. | `ai_dispatch_v2.py:425-432`, 142-151. Strict result maturity must be based on completed outcome end, with source-aware sensitivity. |
| Fingerprint/structure timing | Base fingerprint is sampled at `start_bar-1`; structural feature function also receives `start_bar-1`. Swing extrema require two right-side bars, and the loop does not use any confirmation bar after cutoff. These paths are causal at feature time. | `ai_dispatch.py:265-297,327-331`; `ai_dispatch_v2.py:21-35,51-71,89-116,130-135`. |
| Always-In | **Claim not independently verified.** It does not exist in v2. Later soak code implements causal EMA20 position + slope at `s-1`, but reports say this does not reproduce 2.91/1.50 and exact original ablation source is absent. My causal proxy (close vs EMA20 and EMA20 slope over 10 bars) lowered segment-censored main PF 1.898→1.551 and long PF 1.147→1.196; top1 accuracy fell 14.6%→13.5% / 13.8%→13.3%. Reject this proxy pending a pre-registered new sample. | `soak_granularity.py:20-56,72`; the ablation in Brooks report `al-brooks-price-action-20261209.md:39-51` has no matching v2 implementation. |
| In-segment outcomes | **Fails.** Labels are not the PnL earned within each segment: trades entered inside and exited after count in the old segment; trades entered before and exited inside contribute nothing. Dispatch choices also do not control an actual flat-to-flat portfolio. | `ai_dispatch.py:239-263,302-333`; explicitly no forced liquidation at segment boundary. |
| Micro grades / 175 pool | Grades use the long series and its trailing 30% as OOS, but strategies are selected after looking at that same tail. The 175 A/B pool is generated after dispatch results and is never passed to v2 dispatch; dispatch uses only trend, ichimoku, price_action. Grade split is by entry bar and has no exit embargo. | `ai_dispatch_v2.py:13-15,142,374-390,515-575`. Thus no direct numerical contamination of v2's three-playbook dispatch from the 175 set, but no honest Top-K result exists. |
| Brooks B-grade | B is a post-selection grade across six setups, cloud gate on/off, and R neighborhoods, using main and long trailing OOS that is not exit-embargoed. Breakout-pullback/cloud is a candidate, not independent evidence. H2/L2, failed breakout, and range fade remain rejected; wedge/double-top-bottom watch only. | `brooks_backtest.py:287-333`; `al-brooks-price-action-20261209.md:18-33,39-51`. |
| Playbook provenance | The seven playbooks were optimized on the short main market sample. v2 then chooses features and cash gate by comparing both main and long results. The long sample is also consumed by selection; it is not untouched holdout. Main PF inflation cannot be estimated from source text alone. | Definitions in `ai_dispatch.py:125-237`; dual-sample choice loop `ai_dispatch_v2.py:449-480`; the four `awesome-claude-trading*.md` reports concern standalone strategy optimization and do not validate dispatcher skill. |
| Normalization/thresholds | Per-target mean/std uses only currently eligible library rows, so no full-future global normalization leak was found. However the selected feature set, K=10, Top2, cash thresholds and final config were chosen after viewing both samples. | `ai_dispatch_v2.py:152-176,449-480`. |

**Selection-bias estimate:** exact PF inflation cannot be calculated from the reported “about 15 candidates” because trial-level returns, dependence, and the full researcher variant ledger are absent. A deflated-Sharpe/White-style adjustment is therefore not estimable from available artifacts. The measurable consequence is configuration instability: on segment-censored data, selecting on main half 1 chose base features + K10 inverse weighting + Top2 + v1 cash + 20% shrinkage; reverse selection chose swing/key/Always-In + Top1 + consensus cash, which then produced main-half PF 0.97 and net -19.6. This is a direct winner-selection warning, not a claimed numeric correction.

## Corrected replay and optimization table

The v3 replay starts every segment flat, applies close signal/next open fill and hard 2ATR stop, then liquidates at the segment's final close. Only this closed segment PnL can enter its experience row. The main first-half is the only selection set; long and opposite main half are evaluation. Candidate search is declared in the engine and recorded with 38 tested configs in the quick grid. Reported v3 figures are all 0.01-lot equivalent.

| Candidate | Main IS / opposite half / full | Long full | Decision |
|---|---|---|---|
| Base + K10 inverse + Top2 + consensus, no shrink | PF 1.58 / 2.35 / 1.90; net +354 / +593 / +947; full DD -193 | PF 1.26; net +1,741; DD -699 | Baseline, survives as a conservative research reference only. |
| IS-selected base + K10 inverse + Top2 + v1 cash + 20% prior shrink | PF 1.87 / 2.41 / 2.08; net +393 / +392 / +785; DD -134 | PF 1.34; net +1,588; DD -454 | **Only provisional survivor.** This is a 38-config IS winner; reverse-direction nested test does not validate it. No claim of robust improvement. |
| Swing + key-level structural features, consensus gate | Main PF 1.90 / net +817; long PF 1.15 / net +920; long DD -2,159 | Full numbers from corrected censoring run | Eliminate: structural add-ons damage long robustness and accuracy. |
| Swing + key + Always-In proxy, consensus | Main PF 1.55 / net +561; long PF 1.20 / net +1,257; accuracy 13.5% / 13.3% | — | Eliminate: does not reproduce ablation, accuracy drops. |
| Reverse nested selection | Training half PF 3.16 / +648; held-out main half PF 0.97 / -20; long PF 1.30 / +1,810 | — | Collapse; demonstrates main-half winner instability. |

Cost stress for the provisional configuration (spread multiplied; all else fixed):

| Cost | Main PF / net / DD | Long PF / net / DD |
|---|---|---|
| x1 | 2.08 / +785 / -134 | 1.34 / +1,588 / -454 |
| x2 | 1.78 / +582 / -139 | 1.28 / +1,348 / -470 |
| x3 | 1.72 / +551 / -144 | 1.26 / +1,234 / -471 |

Shuffle of segment results for this chosen configuration, 2,000 permutations (seed 42): main median DD -175, 5th percentile -285, 1st percentile -337; long median -571, 5th -897, 1st -1,124. This ignores serial regime dependence; it is a path-order sensitivity, not a forecast distribution.

The inverse-weight neighbor search is dominated by repeated matrix creation in v2 (`ai_dispatch_v2.py:151-160`) and recomputes per target. v3 caches all pool feature vectors per call and uses vectorized distance computation; the original path took materially longer in the full sweep. On this small corpus the optimization is practical, but absolute wall-clock timing is machine-specific and not treated as a performance claim. v3 preserves CLI result JSON style and provides `--quick` for the locked small grid.

## Always-In and Brooks learning decision

The Always-In 2.91/1.50 PF / 21.3% claim is **not verified**. The v2 code contains no such feature; the later EMA20 variants differ and do not reproduce the claimed delta. My causal EMA20 position+slope proxy is tested on corrected segment-censored labels and loses on both main and long PF/accuracy. Do not merge it into the frozen dispatch fingerprint. The Brooks breakout-pullback/cloud-gate strategy remains the one candidate worth a future pre-registered micro-strategy trial, after walk-forward grading and exit embargo. Rejected H2/L2, failed-breakout, and range-fade are not revived.

## Integration design only (integration remains paused)

- **Dispatch input:** finalized H1 close timestamp, source/feed id, immutable feature vector, current eligible experience-library version, and risk state. Reject stale, malformed, duplicate, or incomplete bars.
- **Dispatch output:** chosen playbook weights, cash/hold state, neighbor ids/distances, score/prior decomposition, config hash, library version, and reason codes. Persist each decision before any simulated order request.
- **Experience write-back:** after a segment is fully closed and all trades/outcomes are mature, append an immutable record with start/end, source, features as known at start, realized costed PnL, trade counts, and engine/config hash. Daily aggregation may summarize but must not rewrite raw observations. Require idempotency on segment key.
- **Chart-reading overlay:** Luna/Codex may emit a structured shadow note (phase, directional bias, key level, invalidation, confidence, timestamp, model/version). Hard limits: cannot submit orders, alter stops/size, bypass risk limits, or self-update features; disagreement is logged and scored prospectively before any future authorization.
- **Paper boundary:** default `DRY_RUN`; no broker credentials in the dispatcher process; an explicit paper adapter is the only permitted execution interface in a later authorized integration. Live routing requires a separate owner decision and independent controls.
- **Kill switch:** pre-register a paired rolling comparison against fixed meta3 over the last 30 completed decision segments, evaluated only after all positions close. Degrade to fixed meta3 if (a) cumulative paired net lags by at least 2R per decision for two consecutive non-overlapping 30-segment windows, or (b) peak-to-trough dispatch drawdown breaches a fixed portfolio risk cap. Once tripped, stay degraded for at least 30 new completed segments and require an external review; no automatic threshold reset or parameter retuning. In dry-run, test with injected failure sequences. Thresholds need owner risk-cap calibration before any integration and are not optimized here.

## Merged ideas

The complete ranked queue, with every Luna idea, duplicate mapping, expected benefit, cost, overfit risk, validation method, and triage response, is in [codex-ideas-provenance-20261209.md](codex-ideas-provenance-20261209.md). Highest decision value per overfit risk:

1. Pre-registration, immutable variant ledger, and multiple-testing correction.
2. Causal data/segment integrity gates and synthetic/null sanity probes.
3. Fixed kill switch design with non-gameable degradation/recovery.
4. Online expert mixture, only after outcomes are mature.
5. Position limits and correlation-aware risk scaling.
6. Offline contextual bandit evaluation with forward replay and action-support checks.

Luna's top ordering is broadly right. I move data integrity ahead of all signal work and require honest walk-forward grading before testing the 175 micro pool. I defer multi-timeframe/news context until point-in-time data and alignment are verified. I agree with “不做” on stacking 175 candidates, RL/meta-learning, and on-chain transfer at current sample size. Contextual bandits, expert mixtures, volatility sizing, Bayesian shrinkage, CBR, HMM, correlation limits, micro grading, session effects, news/macro context, chart review, and further Brooks features remain future experiments unless tested above; each receives a concrete design in the merged pool.

## Reproducible commands and artifacts

- `python3 hunter-reports/ai_dispatch_v2.py` — original-engine arithmetic rerun.
- `python3 hunter-reports/ai_dispatch_v3.py --quick --out /tmp/v3quick.json` — corrected segment replay and compact candidate grid.
- `python3 hunter-reports/codex_v3_nested_20261209.py` — two-direction main split selection/evaluation and x1/x2/x3 cost replay.
- `hunter-reports/codex-code-audit-notes-20261209.md` and `codex-code-audit-probes-20261209.json` — line evidence and crossing-exit counts.
- `hunter-reports/codex-ideas-provenance-20261209.md` — merged 30-entry idea queue (all 26 Luna entries represented, duplicates mapped).

### Deviations and limits

No true independent long-data holdout exists after prior reports used it to select features/configurations. Nested reversal exposes material instability. The v3 candidate grid and IS-only selection reduce direct holdout selection but do not erase historical research choices or support a White reality-check p-value without the full trial ledger. Micro-strategy Top-K was not accepted as validated because the existing A/B pool is post-selected on the same long tail; an honest walk-forward grade/test is specified but not claimed as completed. The final provisional configuration is a research baseline, not a release recommendation.
