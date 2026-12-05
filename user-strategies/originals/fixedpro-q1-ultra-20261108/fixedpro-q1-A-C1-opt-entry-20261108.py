#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PRO-EQ 进场优化验证 (2026-11-08, user order: verify the forwarded entry-
optimization proposal and re-backtest, carefully).
The proposal claims 4 directions; each is tested on REAL data, nothing is
taken on trust:
  G1 极窄止损门: risk<3.5 或 空头 rbr<0.15 拒单
  G2 影线猎杀复活: 止损后出场根收回止损内且出场后逆向<0.20R, 下一根按原止损/止盈重进
  G3 大风险确认线挂 50% Limit 回踩: risk>8.5 不市价追, 挂确认线 50% 分位, 有效 5 根
  E2 确认线升级: 确认 K 线收盘须破 C 点极值 K 线高点(多)/低点(空), 或吃掉前根实体 50%+
Engine control: PRO-EQ must reproduce +1101.51U / 81 trades / 24 SL.
Data: data/XAUUSD_M5_fresh_20261108.csv (validated).
"""
import importlib.util, json
import numpy as np

spec = importlib.util.spec_from_file_location(
    "opt", "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-A-C1-opt-20261108.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

spec2 = importlib.util.spec_from_file_location(
    "pro", "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-A-C1-opt-pro-20261108.py")
# reuse the PRO gates by importing the file's functions via exec of its top part
# (it runs the whole script on import, so instead re-define the gates here)
import csv
from datetime import datetime, timezone

DATA = "/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261108.csv"
BASE = "/home/hatch/workspace/mt5-trader/research/"


def load_bars(path):
    bars = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row["time"])
            bars.append({"time": int(t.timestamp()),
                         "open": float(row["open"]), "high": float(row["high"]),
                         "low": float(row["low"]), "close": float(row["close"])})
    bars.sort(key=lambda b: b["time"])
    return bars


def num(r, k):
    return float(r[k])


def risk_of(r):
    e = num(r, "entry_price"); s = num(r, "stop_init")
    return (e - s) if r["direction"] == "long" else (s - e)


def fmt(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%m-%d %H:%M")


bars = load_bars(DATA)
idx_of = {b["time"]: i for i, b in enumerate(bars)}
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
print(f"bars={len(bars)} q1_signals={len(q1_sigs)}")


def _rbr(entry, sig):
    return m._signed_risk(entry, sig["stop"], sig["dir"]) / sig["width"]


def _pro_pass(feat, i, sig, entry):
    if not m._opt_pass(feat, i, sig, entry):
        return False
    rbr = _rbr(entry, sig)
    if sig["dir"] == 1:
        return rbr >= 0.20
    return sig["width"] >= 30.0 or rbr <= 0.25


def _pro_score(sig):
    bw = sig["width"]; d = sig["dir"]
    if 25.0 <= bw <= 35.0 and d == 1:
        return 95.0
    if 30.0 <= bw <= 35.0 and d == -1:
        return 85.0
    if bw < 25.0 and d == 1:
        return 80.0
    return 70.0


def gate_pro_eq(feat, i, sig, entry):
    return (1.0, _pro_score(sig)) if _pro_pass(feat, i, sig, entry) else (0.0, "")


def gate_pro_g1(feat, i, sig, entry):
    """PRO gate + proposal G1: risk>=3.5 AND NOT (short and rbr<0.15)."""
    if not _pro_pass(feat, i, sig, entry):
        return (0.0, "")
    risk = m._signed_risk(entry, sig["stop"], sig["dir"])
    rbr = risk / sig["width"]
    if risk < 3.5 or (sig["dir"] == -1 and rbr < 0.15):
        return (0.0, "")
    return (1.0, _pro_score(sig))


def report(tag, trades, extra=None):
    st = m.run_stats(tag, trades)
    n_sl = sum(1 for t in trades if t["exit_reason"] == "SL")
    n_tp = sum(1 for t in trades if t["exit_reason"] == "TP")
    sl_loss = sum(t["net"] for t in trades if t["exit_reason"] == "SL")
    print(f"{tag:28s} n={len(trades):3d} TP={n_tp:3d} SL={n_sl:3d}({100*n_sl/max(len(trades),1):.1f}%) "
          f"net={st['net']:+9.2f} PF={st['pf']:.3f} DD={st['max_dd']:.2f} win={st['win_rate']:.1f}% "
          f"SL亏={sl_loss:.2f} IS_PF={st['is']['pf']:.2f} OOS_PF={st['oos']['pf']:.2f} {extra or ''}")
    return {"tag": tag, "net": st["net"], "pf": st["pf"], "dd": st["max_dd"],
            "trades": len(trades), "win_rate": st["win_rate"], "sl": n_sl,
            "tp": n_tp, "sl_loss": sl_loss, "is_pf": st["is"]["pf"],
            "oos_pf": st["oos"]["pf"],
            "monthly": {k: round(v, 2) for k, v in sorted(st["monthly"].items())}}


results = []
# --- control ---
tr, bp, br, gs, ht = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_pro_eq)
assert abs(sum(t["net"] for t in tr) - 1101.51) < 0.05, "PRO-EQ control mismatch"
assert len(tr) == 81
results.append(report("CONTROL PRO-EQ", tr, f"blocked_pos={bp} gated_skip={gs}"))
# --- G1 engine ---
tr_g1, bp1, br1, gs1, ht1 = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_pro_g1)
results.append(report("G1 engine", tr_g1, f"blocked_pos={bp1} gated_skip={gs1}"))

# --- G1 decomposition (post-hoc on control CSV) ---
pro = list(csv.DictReader(open(BASE + "fixedpro-q1-A-C1-opt-pro-pro-eq-trades-20261108.csv")))
tps = [r for r in pro if r["exit_reason"] == "TP"]
sls = [r for r in pro if r["exit_reason"] == "SL"]


def g1_risk(r):
    return risk_of(r) < 3.5


def g1_srbr(r):
    return r["direction"] == "short" and risk_of(r) / num(r, "box_width") < 0.15


for name, fn in (("G1a risk<3.5", g1_risk), ("G1b short rbr<0.15", g1_srbr),
                 ("G1 both", lambda r: g1_risk(r) or g1_srbr(r))):
    ktp = [r for r in tps if fn(r)]
    ksl = [r for r in sls if fn(r)]
    print(f"{name:22s} 误伤TP {len(ktp):2d}笔 {sum(num(r,'net') for r in ktp):+7.2f}U | "
          f"拦截止损 {len(ksl):2d}笔 {sum(num(r,'net') for r in ksl):+7.2f}U | "
          f"净 {sum(num(r,'net') for r in ksl) - sum(num(r,'net') for r in ktp):+7.2f}U")

# --- G2 re-entry simulation on bars ---
def simulate_reentry(r, max_adv_r, require_wick, window=30):
    """Re-enter at the next bar's close after the SL exit bar, same stop/TP.
    Returns (re_net, outcome, re_price, adv_after_re) or None if not qualified."""
    ei = idx_of[int(r["exit_time"])]
    d = 1 if r["direction"] == "long" else -1
    entry = num(r, "entry_price"); stop = num(r, "stop_init"); tp = num(r, "tp_price")
    risk = risk_of(r)
    eb = bars[ei]
    wick = (eb["close"] > stop) if d == 1 else (eb["close"] < stop)
    win = bars[ei + 1: ei + 1 + window]
    if not win:
        return None
    if d == 1:
        worst = min(b["low"] for b in win)
        adv = (stop - worst) / risk
    else:
        worst = max(b["high"] for b in win)
        adv = (worst - stop) / risk
    if adv > max_adv_r:
        return None
    if require_wick and not wick:
        return None
    # re-enter at the close of the bar right after the exit bar
    re_price = win[0]["close"]
    # if the re-entry price is already beyond the stop, the re-entry dies at once
    if (d == 1 and re_price <= stop) or (d == -1 and re_price >= stop):
        return (-(abs(re_price - stop) * 2.0 + 0.36), "SL-immediate", re_price, adv)
    # simulate forward from the bar after the re-entry bar
    for b in win[1:]:
        if d == 1:
            if b["low"] <= stop:
                return (-(abs(re_price - stop) * 2.0 + 0.36), "SL", re_price, adv)
            if b["high"] >= tp:
                return ((tp - re_price) * 2.0 - 0.36, "TP", re_price, adv)
        else:
            if b["high"] >= stop:
                return (-(abs(re_price - stop) * 2.0 + 0.36), "SL", re_price, adv)
            if b["low"] <= tp:
                return ((re_price - tp) * 2.0 - 0.36, "TP", re_price, adv)
    # window ended without TP/SL: exit at last close
    last = win[-1]["close"]
    return ((last - re_price) * 2.0 * d - 0.36, "END", re_price, adv)


print("\n--- G2 re-entry (on control PRO-EQ SLs) ---")
for max_adv, req_wick, label in ((0.20, True, "G2 adv<0.20 + wick"),
                                 (0.20, False, "G2 adv<0.20 no-wick"),
                                 (0.50, True, "G2 adv<0.50 + wick"),
                                 (0.50, False, "G2 adv<0.50 no-wick")):
    tot = 0.0; n_tp = 0; n_sl = 0; detail = []
    for r in sls:
        out = simulate_reentry(r, max_adv, req_wick)
        if out is None:
            continue
        net, oc, rp, adv = out
        tot += net
        if oc == "TP":
            n_tp += 1
        else:
            n_sl += 1
        detail.append(f"{fmt(int(r['exit_time']))} {r['direction']} re@{rp:.2f} {oc} {net:+.2f}")
    print(f"{label:24s} 触发 {len(detail)} 笔, TP {n_tp} / SL {n_sl}, 复活净 {tot:+.2f}U :: {'; '.join(detail)}")

# --- G3 limit 50% retracement (post-hoc on control trades with risk>8.5) ---
def simulate_limit(r, window=5):
    """For risk>8.5 trades: limit at 50% of the entry bar's range.
    Returns (status, new_net) where status in filled-TP / filled-SL / filled-END /
    missed (no fill in window) / dead (stop hit before fill)."""
    ei = idx_of[int(r["entry_time"])]
    d = 1 if r["direction"] == "long" else -1
    entry = num(r, "entry_price"); stop = num(r, "stop_init"); tp = num(r, "tp_price")
    eb = bars[ei]
    limit = (eb["high"] + eb["low"]) / 2.0
    # if the limit is already beyond the stop (bad), skip
    if (d == 1 and limit <= stop) or (d == -1 and limit >= stop):
        return ("bad-limit", num(r, "net"))
    # watch the next `window` bars for a fill (price touches the limit)
    fill_i = None
    for k in range(1, window + 1):
        b = bars[ei + k]
        # stop hit before fill -> signal dead
        if (d == 1 and b["low"] <= stop) or (d == -1 and b["high"] >= stop):
            return ("dead", num(r, "net"))
        if (d == 1 and b["low"] <= limit) or (d == -1 and b["high"] >= limit):
            fill_i = ei + k
            break
        # TP hit before fill -> missed the move
        if (d == 1 and b["high"] >= tp) or (d == -1 and b["low"] <= tp):
            return ("missed", 0.0)
    if fill_i is None:
        return ("missed", 0.0)
    # filled at the limit; simulate from the fill bar onward (same stop/TP)
    for b in bars[fill_i + 1: fill_i + 31]:
        if d == 1:
            if b["low"] <= stop:
                return ("filled-SL", -(abs(limit - stop) * 2.0 + 0.36))
            if b["high"] >= tp:
                return ("filled-TP", (tp - limit) * 2.0 - 0.36)
        else:
            if b["high"] >= stop:
                return ("filled-SL", -(abs(limit - stop) * 2.0 + 0.36))
            if b["low"] <= tp:
                return ("filled-TP", (limit - tp) * 2.0 - 0.36)
    last = bars[fill_i + 30]["close"]
    return ("filled-END", (last - limit) * 2.0 * d - 0.36)


print("\n--- G3 limit 50% (risk>8.5, on control PRO-EQ trades) ---")
big = [r for r in pro if risk_of(r) > 8.5]
print(f"risk>8.5 的交易: {len(big)} 笔 (TP {sum(1 for r in big if r['exit_reason']=='TP')} / "
      f"SL {sum(1 for r in big if r['exit_reason']=='SL')}), 原净值 "
      f"{sum(num(r,'net') for r in big):+.2f}U")
g3_tot = 0.0
for r in big:
    st, net = simulate_limit(r)
    g3_tot += net
    print(f"  {fmt(int(r['entry_time']))} {r['direction']:5s} risk={risk_of(r):5.2f} "
          f"原{ r['exit_reason']} {num(r,'net'):+7.2f} -> G3 {st:11s} {net:+7.2f}")
print(f"  G3 合计: {g3_tot:+.2f}U (原合计 {sum(num(r,'net') for r in big):+.2f}U, "
      f"变化 {g3_tot - sum(num(r,'net') for r in big):+.2f}U)")

# --- E2 engulfing confirmation (post-hoc on all 81) ---
def c_candle(ei, d, stop):
    """Most recent bar before ei whose low (long) / high (short) equals the stop."""
    for j in range(ei - 1, max(ei - 60, -1), -1):
        if d == 1 and abs(bars[j]["low"] - stop) < 1e-9:
            return j
        if d == -1 and abs(bars[j]["high"] - stop) < 1e-9:
            return j
    return None


print("\n--- E2 confirming-candle upgrade (all 81 PRO trades) ---")
varA = {"TP": 0, "SL": 0, "TP_fail": 0, "SL_fail": 0, "noC": 0}
varB = {"TP": 0, "SL": 0, "TP_fail": 0, "SL_fail": 0}
for r in pro:
    ei = idx_of[int(r["entry_time"])]
    d = 1 if r["direction"] == "long" else -1
    stop = num(r, "stop_init")
    oc = r["exit_reason"]
    cj = c_candle(ei, d, stop)
    if cj is None:
        varA["noC"] += 1
        continue
    cb = bars[cj]; eb = bars[ei]; pb = bars[ei - 1]
    # variant A: confirming close beyond the C candle's extreme (high for long)
    if d == 1:
        passA = eb["close"] > cb["high"]
        body = abs(pb["close"] - pb["open"])
        passB = eb["close"] > pb["open"] + 0.5 * body if pb["close"] >= pb["open"] else eb["close"] > pb["close"] + 0.5 * body
    else:
        passA = eb["close"] < cb["low"]
        body = abs(pb["close"] - pb["open"])
        passB = eb["close"] < pb["open"] - 0.5 * body if pb["close"] <= pb["open"] else eb["close"] < pb["close"] - 0.5 * body
    for var, p in ((varA, passA), (varB, passB)):
        if p:
            var["TP" if oc == "TP" else "SL"] += 1
        else:
            var["TP_fail" if oc == "TP" else "SL_fail"] += 1
print(f"  变体A (确认收盘破 C 点 K 线极值): 通过 TP {varA['TP']} / SL {varA['SL']} | "
      f"拦下 TP {varA['TP_fail']} / SL {varA['SL_fail']} | 找不到C点 {varA['noC']} 笔")
print(f"  变体B (确认收盘吃掉前根实体 50%+): 通过 TP {varB['TP']} / SL {varB['SL']} | "
      f"拦下 TP {varB['TP_fail']} / SL {varB['SL_fail']}")

json.dump(results, open(BASE + "fixedpro-q1-A-C1-opt-entry-summary-20261108.json", "w"),
          ensure_ascii=False, indent=2)
print("\nOK - summary JSON written")
