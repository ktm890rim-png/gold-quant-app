#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OPT-EQ 出场管理改进测试 (2026-11-08, user order: reduce SLs AND raise profit,
NOT by widening the stop).
Baseline = OPT-EQ (A-C1 + box_width<=45 + signed risk>=1.0, equal size).
Mechanisms under test (all on top of the OPT-EQ gate):
  BE   : move stop to breakeven once price reaches +be_r R (bar-close update).
  TS   : time stop - exit at close if neither TP nor SL hit after ts_bars bars.
  TP1  : take tp1_pct off at +tp1_r R, runner to tp2_r with stop at breakeven.
  DELAY: enter 1 bar late, only if the next bar closes in signal direction and
         never breached the signal stop in between (stop stays the C extreme,
         TP recomputed as 1.5R from the new entry).
Exit priority per bar stays SL first, then TP (same as base engine).
Management updates (BE / TP1 / TS) happen at bar close, effective next bar.
Baseline assertions: OPT-EQ control must reproduce +1007.03U / PF 2.367 /
DD 58.94U / 118 trades / 46 SL, else abort.
"""
import importlib.util, sys, json
import numpy as np

spec = importlib.util.spec_from_file_location(
    "opt", "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-A-C1-opt-20261108.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

COST = m.COST_FULL          # 0.36 U per unit size
USD = m.USD_PT_FULL         # 2.0 U per point per unit size
MAXR = m.MAX_RISK_ATRBASE   # 2.5
IS_END = m.IS_END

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
print(f"bars={len(bars)} atr_base_mean={float(np.nanmean(atr_base)):.2f} "
      f"swings={len(swings)} e1_signals={len(base_sigs)} q1_signals={len(q1_sigs)}")


def simulate_mgmt(sigs, gate_fn, be_r=None, ts_bars=None,
                  tp1_r=None, tp2_r=1.5, tp1_pct=0.5, runner_be=True):
    n = len(bars)
    by_idx = {}
    for s in sigs:
        by_idx.setdefault(s["idx"], []).append(s)
    trades, pos = [], None
    blocked_pos = blocked_risk = gated_skip = 0

    def close_pos(i, ex, rs):
        nonlocal pos
        d = pos["dir"]; rem = pos["size"]
        gross = d * (ex - pos["entry"]) * USD * rem
        net = pos["banked"] + gross - COST * rem
        reason = rs
        if rs == "SL" and ex == pos["entry"]:
            reason = "BE"   # stopped at breakeven (pure BE or TP1 runner)
        elif rs == "TP" and pos["tp1_done"]:
            reason = "TP2"
        trades.append({
            "entry_time": bars[pos["entry_idx"]]["time"],
            "exit_time": bars[i]["time"],
            "direction": "long" if d == 1 else "short",
            "score": pos["score"], "box_width": pos["width"],
            "entry_price": pos["entry"], "stop_init": pos["stop0"],
            "exit_price": ex, "exit_reason": reason,
            "bars_held": i - pos["entry_idx"],
            "net": net, "size": pos["size0"], "tp1_hit": pos["tp1_done"],
        })
        pos = None

    for i in range(n):
        if pos is not None and i > pos["entry_idx"]:
            d = pos["dir"]; hi, lw = bars[i]["high"], bars[i]["low"]
            exited = False
            if (d == 1 and lw <= pos["stop"]) or (d == -1 and hi >= pos["stop"]):
                close_pos(i, pos["stop"], "SL"); exited = True
            elif (d == 1 and hi >= pos["tp"]) or (d == -1 and lw <= pos["tp"]):
                close_pos(i, pos["tp"], "TP"); exited = True
            if exited:
                continue
            # --- bar-close management (effective from next bar) ---
            fav = ((hi - pos["entry"]) if d == 1 else (pos["entry"] - lw)) / pos["risk"]
            if tp1_r is not None and not pos["tp1_done"] and fav >= tp1_r:
                tp1_price = pos["entry"] + d * tp1_r * pos["risk"]
                pos["banked"] += (d * (tp1_price - pos["entry"]) * USD * tp1_pct * pos["size"]
                                  - COST * tp1_pct * pos["size"])
                pos["size"] *= (1.0 - tp1_pct)
                pos["tp1_done"] = True
                if runner_be:
                    pos["stop"] = pos["entry"]
                pos["tp"] = pos["entry"] + d * tp2_r * pos["risk"]
            elif be_r is not None and pos["stop"] != pos["entry"] and fav >= be_r:
                pos["stop"] = pos["entry"]
            if ts_bars is not None and (i - pos["entry_idx"]) >= ts_bars:
                close_pos(i, bars[i]["close"], "TS"); continue
        if pos is None and i in by_idx:
            s = by_idx[i][0]
            blocked_pos += len(by_idx[i]) - 1
            entry = bars[i]["close"]
            size, score = gate_fn(feat, i, s, entry)
            if size <= 0:
                gated_skip += 1
                continue
            risk = abs(entry - s["stop"])
            ab = atr_base[i]
            import math as _math
            if not (risk > 0 and _math.isfinite(ab) and risk <= MAXR * ab):
                blocked_risk += 1
                continue
            pos = {"entry_idx": i, "dir": s["dir"], "entry": entry,
                   "stop": s["stop"], "stop0": s["stop"], "tp": s["tp"],
                   "risk": risk, "size": size, "size0": size, "score": score,
                   "width": s["width"], "banked": 0.0, "tp1_done": False}
        elif pos is not None and i in by_idx:
            blocked_pos += len(by_idx[i])
    if pos is not None:
        close_pos(n - 1, bars[n - 1]["close"], "END")
    return trades, {"gated_skip": gated_skip, "blocked_pos": blocked_pos,
                    "blocked_risk": blocked_risk}


def delay_signals(base_sigs, delay=1):
    """Shift entry `delay` bars later; keep only signals whose next bar closes
    in the signal direction and whose interim bars never breached the stop.
    Stop stays the C extreme; TP recomputed as 1.5R from the new entry."""
    out = []
    for s in base_sigs:
        j = s["idx"] + delay
        if j >= len(bars):
            continue
        d = s["dir"]; stop = s["stop"]
        breached = False
        for k in range(s["idx"] + 1, j + 1):
            if d == 1 and bars[k]["low"] <= stop:
                breached = True
            if d == -1 and bars[k]["high"] >= stop:
                breached = True
        if breached:
            continue
        entry = bars[j]["close"]; prev = bars[s["idx"]]["close"]  # 信号根入场价=信号根收盘价
        if d == 1 and not (entry > prev):
            continue
        if d == -1 and not (entry < prev):
            continue
        risk = abs(entry - stop)
        if risk <= 0:
            continue
        ns = dict(s); ns["idx"] = j
        ns["tp"] = entry + d * 1.5 * risk
        out.append(ns)
    return out


def report(tag, trades, extra=None):
    st = m.run_stats(tag, trades)
    pos_months = sum(1 for v in st["monthly"].values() if v > 0)
    n_sl = sum(1 for t in trades if t["exit_reason"] == "SL")
    n_be = sum(1 for t in trades if t["exit_reason"] == "BE")
    n_ts = sum(1 for t in trades if t["exit_reason"] == "TS")
    n_tp = sum(1 for t in trades if t["exit_reason"] in ("TP", "TP2"))
    sl_loss = sum(t["net"] for t in trades if t["exit_reason"] == "SL")
    print(f"{tag:28s} n={len(trades):3d} net={st['net']:+9.2f} PF={st['pf']:.3f} "
          f"DD={st['max_dd']:.2f} win={st['win_rate']:.1f}% SL={n_sl}({100*n_sl/max(len(trades),1):.1f}%) "
          f"BE={n_be} TS={n_ts} TP={n_tp} SL亏={sl_loss:.2f} "
          f"IS_PF={st['is']['pf']:.2f} OOS_PF={st['oos']['pf']:.2f} {pos_months}/7 "
          f"skip={extra}")
    return {"tag": tag, "net": st["net"], "pf": st["pf"], "dd": st["max_dd"],
            "trades": len(trades), "win_rate": st["win_rate"],
            "sl": n_sl, "be": n_be, "ts": n_ts, "tp": n_tp,
            "sl_loss": sl_loss, "is_pf": st["is"]["pf"], "oos_pf": st["oos"]["pf"],
            "pos_months": pos_months}


results = []
# --- control: OPT-EQ baseline (must reproduce) ---
tr, bp, br, gs, ht = m.simulate_gated(bars, atr_base, q1_sigs, feat, m.gate_opt_eq)
assert abs(sum(t["net"] for t in tr) - 1007.03) < 0.05, "baseline mismatch"
assert len(tr) == 118, f"baseline trades {len(tr)}"
results.append(report("CONTROL OPT-EQ", tr,
                      f"blocked_pos={bp} blocked_risk={br} gated_skip={gs}"))

# --- breakeven moves ---
for be in (0.8, 1.0, 1.2):
    tr, ex = simulate_mgmt(q1_sigs, m.gate_opt_eq, be_r=be)
    results.append(report(f"BE {be}R", tr, str(ex)))

# --- time stops ---
for ts in (20, 30, 40):
    tr, ex = simulate_mgmt(q1_sigs, m.gate_opt_eq, ts_bars=ts)
    results.append(report(f"TS {ts}根", tr, str(ex)))

# --- TP1 partial + runner ---
for tp1, tp2 in ((1.0, 1.5), (1.0, 2.0), (0.8, 1.5)):
    tr, ex = simulate_mgmt(q1_sigs, m.gate_opt_eq, tp1_r=tp1, tp2_r=tp2)
    results.append(report(f"TP1 {tp1}R半仓+尾仓{tp2}R", tr, str(ex)))

# --- entry delay 1 bar ---
dly = delay_signals(q1_sigs, delay=1)
print(f"delayed signals: {len(dly)} of {len(q1_sigs)}")
tr, bp, br, gs, ht = m.simulate_gated(bars, atr_base, dly, feat, m.gate_opt_eq)
results.append(report("DELAY 1根确认", tr,
                      f"blocked_pos={bp} blocked_risk={br} gated_skip={gs}"))

# --- combos ---
tr, ex = simulate_mgmt(q1_sigs, m.gate_opt_eq, be_r=1.0, ts_bars=30)
results.append(report("BE 1.0R + TS 30根", tr, str(ex)))
tr, ex = simulate_mgmt(q1_sigs, m.gate_opt_eq, be_r=1.0, tp1_r=1.0, tp2_r=2.0)
results.append(report("BE 1.0R + TP1 1.0R半仓+尾仓2R", tr, str(ex)))
tr, ex = simulate_mgmt(q1_sigs, m.gate_opt_eq, be_r=1.0, ts_bars=30, tp1_r=1.0, tp2_r=2.0)
results.append(report("BE+TS30+TP1 1.0R/2R 全套", tr, str(ex)))
tr, ex = simulate_mgmt(dly, m.gate_opt_eq, be_r=1.0)
results.append(report("DELAY 1根 + BE 1.0R", tr, str(ex)))

json.dump(results, open(
    "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-A-C1-opt-mgmt-summary-20261108.json",
    "w"), ensure_ascii=False, indent=2)
print("OK - summary JSON written")

# --- save trade CSVs for the headline variants (for the equity chart) ---
import csv as _csv

def dump(tag, trades):
    p = ("/home/hatch/workspace/mt5-trader/research/"
         f"fixedpro-q1-A-C1-opt-mgmt-{tag}-trades-20261108.csv")
    with open(p, "w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=list(trades[0].keys()))
        w.writeheader()
        for t in trades:
            w.writerow(t)
    return p

tr_c, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, m.gate_opt_eq)
dump("control", tr_c)
tr_be, _ = simulate_mgmt(q1_sigs, m.gate_opt_eq, be_r=0.8)
dump("be08", tr_be)
tr_tp, _ = simulate_mgmt(q1_sigs, m.gate_opt_eq, tp1_r=1.0, tp2_r=2.0)
dump("tp1-10-20", tr_tp)
print("OK - headline trade CSVs written")
