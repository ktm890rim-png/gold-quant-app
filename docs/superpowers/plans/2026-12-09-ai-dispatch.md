# AI Dispatch Implementation Plan

Goal: implement the owner's approved browser-only dispatch/fixed comparison, no publishing or live gate changes.
Architecture: isolated pure H1 market/features/decision/execution modules, shared live quote consumer, persisted paper account and dispatch research state, dedicated black status view.

- [x] Generate compact real source library/core registry/H1 seed and Python parity fixtures.
- [x] Test and port market fingerprint, kNN decision and all-playbook counterfactual simulation.
- [x] Integrate UTC segment runtime, equal budget sizing, fixed round-3, kill switch and write-back.
- [x] Extend scoped paper magics/risk/persistence and backend disabled observation pins.
- [x] Add dispatch view, four module summary, export/reset controls.
- [x] Run parity, browser render, Bun build/tests and Python suite; document exact deviations and sizes.

Decisions: UTC day segments override research observed-bar segmentation. Registry core 110 is eligibility metadata; execution remains verified v2 playbooks. Always In = close vs EMA20 and EMA20 vs EMA20 five observed bars ago; regenerate this feature for historical library from real source bars (no imputation). No data gap interpolation. Existing M5 strategies retain their rules and scoped risk envelope.

Browser screenshots are blocked by Chromium startup domain-policy requirements; actual component static rendering verified. Full report: reports/ai-dispatch-integration-20261209.md.
