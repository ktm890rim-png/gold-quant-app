# Approved audit merge plan

Owner specification: 2026-12-09 MERGE AUDIT CONCLUSIONS, implementation explicitly approved this run.

- [x] Rebuild 591 archived rows from source CSVs with ai_dispatch_v3.segment_run; retain base fingerprints and segment identity; record signed/raw-0.02 delta statistics and input hashes.
- [x] Generate frontend base-only library and v3 decision/market/segment fixtures reproducibly with build_dispatch_data.py.
- [x] Test and implement exact K10 inverse, Top2, v1 cash, 20% eligible-pool mean shrinkage.
- [x] Test and implement 30+30 paired lag windows ($5 R, $300/window), $50 absolute drawdown cap, and pure latch/review-reset helpers; leave forbidden runtime wiring to Luna with exact instructions.
- [x] Update dispatch tests and permitted labels; run targeted Bun, Python and reproducibility checks, inspect full suite without chasing feed changes.
- [x] Report evidence, files, risk calibration, slow protection, and deferred wiring. No push/publish/live actions.
