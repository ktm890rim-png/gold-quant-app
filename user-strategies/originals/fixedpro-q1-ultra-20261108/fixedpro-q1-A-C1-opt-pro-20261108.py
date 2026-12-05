#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OPT-PRO 健康进场验证 (2026-11-08, user order: verify the external proposal).
Proposal (Gemini): on top of OPT-EQ (A-C1 + box_width<=45 + signed risk>=1.0),
add asymmetric health-entry gates:
  Long : risk_box_ratio = signed_init_risk / box_width >= 0.20
  Short: box_width >= 30.0  OR  (box_width < 30.0 AND risk_box_ratio <= 0.25)
New scoring (proposal code): 95 = long 25-35, 85 = short 30-35, 80 = long <25,
else 70; boost 1.5x when score>=80.
PRO-SAFE: boost only when init_risk <= 12.5 as well.
Control assertions: OPT-EQ must reproduce +1007.03U / PF 2.367 / DD 58.94U /
118 trades / 46 SL, and OPT-DYN +1376.10U / PF 2.455 / DD 88.41U / 118 trades,
else abort. Then run PRO-EQ / PRO-DYN / PRO-SAFE + threshold sensitivity.
Data: data/XAUUSD_M5_fresh_20261108.csv (validated 2026-11-08: 32964 rows,
2026-05-24 22:00 ~ 2026-11-06 21:55 UTC; fresh 5x1m spot check 2026-10-06
00:00 bar O/H/L/C identical to CSV).
"""
import importlib.util, json
import numpy as np

spec = importlib.util.spec_from_file_location(
    "opt", "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-A-C1-opt-20261108.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

bars = m.load_bars("/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261108.csv")
atr = np.array(m.atr_arr(bars, 14), dtype=float)
atr_base = np.array(m._sma_finite(list(atr), 40), dtype=float)
h = np.array([b["high"] for b in bars])
lo = np.array([b["low"] for b in bars])
swings = m.find_swings(h, lo)
feat = m.build_features(bars)
base_sigs = m.gen_elliott_abc(bars, atr, swings)
for s in base_sigs:
    s["mode"] = "E1_elliott_abc"
q1_sigs = m.transform_signals(base_sigs, bars, atr, 0.0, 1.5)
print(f"bars={len(bars)} e1_signals={len(base_sigs)} q1_signals={len(q1_sigs)}")


def _rbr(entry, sig):
    return m._signed_risk(entry, sig["stop"], sig["dir"]) / sig["width"]


def _pro_pass(feat, i, sig, entry, long_rbr=0.20, short_bw_min=30.0,
              short_rbr_max=0.25):
    if not m._opt_pass(feat, i, sig, entry):
        return False
    rbr = _rbr(entry, sig)
    if sig["dir"] == 1:
        return rbr >= long_rbr
    bw = sig["width"]
    return bw >= short_bw_min or rbr <= short_rbr_max


def _pro_score(sig):
    bw = sig["width"]; d = sig["dir"]
    if 25.0 <= bw <= 35.0 and d == 1:
        return 95.0
    if 30.0 <= bw <= 35.0 and d == -1:
        return 85.0
    if bw < 25.0 and d == 1:
        return 80.0
    return 70.0


def gate_pro_eq(feat, i, sig, entry, **kw):
    return (1.0, _pro_score(sig)) if _pro_pass(feat, i, sig, entry, **kw) else (0.0, "")


def gate_pro_dyn(feat, i, sig, entry, **kw):
    if not _pro_pass(feat, i, sig, entry, **kw):
        return (0.0, "")
    sc = _pro_score(sig)
    return (1.5, sc) if sc >= 80.0 else (1.0, sc)


def gate_pro_safe(feat, i, sig, entry, **kw):
    if not _pro_pass(feat, i, sig, entry, **kw):
        return (0.0, "")
    sc = _pro_score(sig)
    risk = m._signed_risk(entry, sig["stop"], sig["dir"])
    boost = sc >= 80.0 and risk <= 12.5
    return (1.5, sc) if boost else (1.0, sc)


def report(tag, trades, extra=None):
    st = m.run_stats(tag, trades)
    pos_months = sum(1 for v in st["monthly"].values() if v > 0)
    n_sl = sum(1 for t in trades if t["exit_reason"] == "SL")
    n_tp = sum(1 for t in trades if t["exit_reason"] == "TP")
    sl_loss = sum(t["net"] for t in trades if t["exit_reason"] == "SL")
    print(f"{tag:32s} n={len(trades):3d} TP={n_tp:3d} SL={n_sl:3d}({100*n_sl/max(len(trades),1):.1f}%) "
          f"net={st['net']:+9.2f} PF={st['pf']:.3f} DD={st['max_dd']:.2f} win={st['win_rate']:.1f}% "
          f"SL亏={sl_loss:.2f} IS_PF={st['is']['pf']:.2f} OOS_PF={st['oos']['pf']:.2f} {pos_months}/7 "
          f"skip={extra}")
    return {"tag": tag, "net": st["net"], "pf": st["pf"], "dd": st["max_dd"],
            "trades": len(trades), "win_rate": st["win_rate"], "sl": n_sl,
            "tp": n_tp, "sl_loss": sl_loss, "is_pf": st["is"]["pf"],
            "oos_pf": st["oos"]["pf"], "pos_months": pos_months,
            "monthly": {k: round(v, 2) for k, v in sorted(st["monthly"].items())}}


results = []
# --- controls (must reproduce) ---
tr, bp, br, gs, ht = m.simulate_gated(bars, atr_base, q1_sigs, feat, m.gate_opt_eq)
assert abs(sum(t["net"] for t in tr) - 1007.03) < 0.05, "OPT-EQ mismatch"
assert len(tr) == 118
results.append(report("CONTROL OPT-EQ", tr, f"blocked_pos={bp} blocked_risk={br} gated_skip={gs}"))
tr, bp, br, gs, ht = m.simulate_gated(bars, atr_base, q1_sigs, feat, m.gate_opt_dyn)
assert abs(sum(t["net"] for t in tr) - 1376.10) < 0.05, "OPT-DYN mismatch"
assert len(tr) == 118
results.append(report("CONTROL OPT-DYN", tr, f"blocked_pos={bp} blocked_risk={br} gated_skip={gs}"))

# --- PRO variants (proposal gates, engine run) ---
for tag, gate in (("PRO-EQ", gate_pro_eq), ("PRO-DYN", gate_pro_dyn),
                  ("PRO-SAFE", gate_pro_safe)):
    tr, bp, br, gs, ht = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate)
    results.append(report(tag + " (engine)", tr,
                          f"blocked_pos={bp} blocked_risk={br} gated_skip={gs}"))
    # save trade CSV for the report
    import csv as _csv
    p = ("/home/hatch/workspace/mt5-trader/research/"
         f"fixedpro-q1-A-C1-opt-pro-{tag.lower()}-trades-20261108.csv")
    with open(p, "w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=list(tr[0].keys()))
        w.writeheader()
        for t in tr:
            w.writerow(t)

# --- sensitivity: vary the three PRO thresholds (EQ sizing) ---
print("--- sensitivity (PRO-EQ sizing) ---")
for lr in (0.15, 0.20, 0.25):
    tr, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat,
                              lambda f, i, s, e, _lr=lr: gate_pro_eq(f, i, s, e, long_rbr=_lr))
    results.append(report(f"SENS long_rbr>={lr}", tr))
for sb in (25.0, 30.0, 35.0):
    tr, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat,
                              lambda f, i, s, e, _sb=sb: gate_pro_eq(f, i, s, e, short_bw_min=_sb))
    results.append(report(f"SENS short_bw_min>={sb:.0f}", tr))
for sr in (0.20, 0.25, 0.30):
    tr, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat,
                              lambda f, i, s, e, _sr=sr: gate_pro_eq(f, i, s, e, short_rbr_max=_sr))
    results.append(report(f"SENS short_rbr_max<={sr}", tr))

json.dump(results, open(
    "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-A-C1-opt-pro-summary-20261108.json",
    "w"), ensure_ascii=False, indent=2)
print("OK - summary JSON written")
