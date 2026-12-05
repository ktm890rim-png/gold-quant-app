#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ULTRA 第十一轮：提案 4 漏洞核验 + 5 引擎 + 组合 A/B 的引擎级实测。
提案数字一律不采信，只认本脚本跑出来的数。全部变体在 K 线上逐笔模拟。
口径：0.02 手=每点 2U、0.03 手=每点 3U；手续费 0.36U/笔（0.03 手档 0.54U）；
单仓；入场=信号根收盘价；出场先 SL 后 TP；IS 05-24~10-05 / OOS 10-06~11-06（按出场时间）。
基线断言：PRO-EQ +1101.51/81/24SL；PRO-DYN +1503.21/81；PRO-EQ+G2 +1171.02/84；
PRO-DYN+G2 +1607.47/84。断言不过即停。
数据：data/XAUUSD_M5_fresh_20261108.csv（32,964 根）。
"""
import importlib.util, json, csv, math
import numpy as np
from datetime import datetime, timezone

spec = importlib.util.spec_from_file_location(
    "opt", "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-A-C1-opt-20261108.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

BASE = "/home/hatch/workspace/mt5-trader/research/"
DATA = "/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261108.csv"


def fmt(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%m-%d %H:%M")


def fmt_full(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


def hm(ts):
    dt = datetime.fromtimestamp(ts, timezone.utc)
    return dt.hour, dt.minute


bars = m.load_bars(DATA)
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
print(f"bars={len(bars)} q1_signals={len(q1_sigs)}", flush=True)


# ---------------- PRO 门控（第八轮原样，参数化） ----------------

def _rbr(entry, sig):
    return m._signed_risk(entry, sig["stop"], sig["dir"]) / sig["width"]


def _pro_pass(feat, i, sig, entry, long_rbr=0.20, short_bw_min=30.0, short_rbr_max=0.25):
    if not m._opt_pass(feat, i, sig, entry):
        return False
    rbr = _rbr(entry, sig)
    if sig["dir"] == 1:
        return rbr >= long_rbr
    return sig["width"] >= short_bw_min or rbr <= short_rbr_max


def _pro_score(sig):
    bw = sig["width"]; d = sig["dir"]
    if 25.0 <= bw <= 35.0 and d == 1:
        return 95.0
    if 30.0 <= bw <= 35.0 and d == -1:
        return 85.0
    if bw < 25.0 and d == 1:
        return 80.0
    return 70.0


def _risk(entry, sig):
    return m._signed_risk(entry, sig["stop"], sig["dir"])


def gate_pro_eq(feat, i, sig, entry, **kw):
    return (1.0, _pro_score(sig)) if _pro_pass(feat, i, sig, entry, **kw) else (0.0, "")


def gate_pro_dyn(feat, i, sig, entry, **kw):
    if not _pro_pass(feat, i, sig, entry, **kw):
        return (0.0, "")
    sc = _pro_score(sig)
    return (1.5, sc) if sc >= 80.0 else (1.0, sc)


# ---------------- E2 T-Gate ----------------

def _tgate_block(i, score, code=True):
    hh, mm = hm(bars[i]["time"])
    if code:  # 代码版：禁 12:00-12:25；禁 19:00-19:59（评分<95）
        if hh == 12 and mm <= 25:
            return True
        if hh == 19 and score < 95:
            return True
    else:     # 文字版：禁 12:00-12:30；禁 19:00-20:30（评分<95）
        if hh == 12 and mm <= 30:
            return True
        if (hh == 19 or (hh == 20 and mm <= 30)) and score < 95:
            return True
    return False


def gate_tgate_eq(code=True, **kw):
    def g(feat, i, sig, entry):
        if not _pro_pass(feat, i, sig, entry, **kw):
            return (0.0, "")
        sc = _pro_score(sig)
        if _tgate_block(i, sc, code):
            return (0.0, "")
        return (1.0, sc)
    return g


# ---------------- E3 V-Sizing ----------------

def gate_vsizing(code=True, **kw):
    def g(feat, i, sig, entry):
        if not _pro_pass(feat, i, sig, entry, **kw):
            return (0.0, "")
        sc = _pro_score(sig)
        risk = _risk(entry, sig)
        if code:  # 代码版：高分且 Risk<=12.5 才 1.5，否则 1.0
            size = 1.5 if (sc >= 80.0 and risk <= 12.5) else 1.0
        else:     # 文字版：再加 Risk>13 且评分==70 -> 0.5（0.01 手）
            if sc >= 80.0 and risk <= 12.5:
                size = 1.5
            elif risk > 13.0 and sc == 70.0:
                size = 0.5
            else:
                size = 1.0
        return (size, sc)
    return g


# ---------------- E6 Regime-TP：改信号 TP ----------------

def regime_tp_sigs(tp_r):
    out = []
    for s in q1_sigs:
        ns = dict(s)
        sc = _pro_score(s)
        hh = hm(bars[s["idx"]]["time"])[0]
        if sc >= 85.0 and (hh <= 6 or 13 <= hh <= 16):
            entry = bars[s["idx"]]["close"]
            risk = abs(entry - s["stop"])
            ns["tp"] = entry + s["dir"] * tp_r * risk
        out.append(ns)
    return out


# ---------------- G2 复活单 ----------------

def _mk_reentry(parent, re_idx, ex_idx, ex_price, reason, size_mult, score):
    d = 1 if parent["direction"] == "long" else -1
    entry = bars[re_idx]["close"]
    upt = 2.0 * size_mult
    cost = 0.36 * size_mult
    gross = d * (ex_price - entry) * upt
    return {
        "entry_time": bars[re_idx]["time"], "exit_time": bars[ex_idx]["time"],
        "direction": parent["direction"], "mode": "G2_reentry", "track": "g2",
        "score": score, "box_width": parent["box_width"],
        "entry_price": entry, "stop_init": parent["stop_init"],
        "tp1_price": "", "tp_price": parent["tp_price"], "tp1_hit": False,
        "exit_price": ex_price, "exit_reason": reason,
        "bars_held": ex_idx - re_idx,
        "gross": round(gross, 2), "net": round(gross - cost, 2),
        "size": size_mult,
    }


def _fwd_from(parent, re_idx, size_mult, score, window=30):
    """从复活根的下一根起按原 SL/TP 模拟，最远到 exit bar + window 根。返回复活单。"""
    d = 1 if parent["direction"] == "long" else -1
    stop = parent["stop_init"]; tp = parent["tp_price"]
    ei = idx_of[parent["exit_time"]]
    end_i = min(ei + window, len(bars) - 1)
    re_price = bars[re_idx]["close"]
    if (d == 1 and re_price <= stop) or (d == -1 and re_price >= stop):
        return _mk_reentry(parent, re_idx, re_idx, re_price, "SL-immediate",
                           size_mult, score)
    for j in range(re_idx + 1, end_i + 1):
        b = bars[j]
        if (d == 1 and b["low"] <= stop) or (d == -1 and b["high"] >= stop):
            return _mk_reentry(parent, re_idx, j, stop, "SL", size_mult, score)
        if (d == 1 and b["high"] >= tp) or (d == -1 and b["low"] <= tp):
            return _mk_reentry(parent, re_idx, j, tp, "TP", size_mult, score)
    last = bars[end_i]["close"]
    return _mk_reentry(parent, re_idx, end_i, last, "END", size_mult, score)


def simulate_reentry_orig(base_trades, max_adv_r=0.20, require_wick=False,
                          window=30, size_fn=None):
    """第十轮原版 G2（事后 adv 筛选，仅作对照断言用）：复活价=exit 后第 1 根收盘。"""
    out = []
    for r in base_trades:
        if r["exit_reason"] != "SL":
            continue
        risk = abs(r["entry_price"] - r["stop_init"])
        d = 1 if r["direction"] == "long" else -1
        stop = r["stop_init"]
        ei = idx_of[r["exit_time"]]
        eb = bars[ei]
        wick = (eb["close"] > stop) if d == 1 else (eb["close"] < stop)
        win = bars[ei + 1: ei + 1 + window]
        if not win:
            continue
        if d == 1:
            worst = min(b["low"] for b in win)
            adv = (stop - worst) / risk
        else:
            worst = max(b["high"] for b in win)
            adv = (worst - stop) / risk
        if adv > max_adv_r:
            continue
        if require_wick and not wick:
            continue
        size_mult = size_fn(r) if size_fn else 1.0
        out.append(_fwd_from(r, ei + 1, size_mult, float(r["score"]), window))
    return out


def g2_diagnose(base_trades, overshoot_max=0.18):
    """对每笔 SL 母单逐笔算因果量：当根超调、收回与否、次根反包与否。"""
    diags = []
    for r in base_trades:
        if r["exit_reason"] != "SL":
            continue
        risk = abs(r["entry_price"] - r["stop_init"])
        d = 1 if r["direction"] == "long" else -1
        stop = r["stop_init"]
        ei = idx_of[r["exit_time"]]
        eb = bars[ei]
        ov = (stop - eb["low"]) / risk if d == 1 else (eb["high"] - stop) / risk
        inside_eb = (eb["close"] > stop) if d == 1 else (eb["close"] < stop)
        nb = bars[ei + 1] if ei + 1 < len(bars) else None
        mid = (eb["open"] + eb["close"]) / 2.0
        inside_nb = None; beyond_mid = None
        if nb is not None:
            inside_nb = bool((nb["close"] > stop) if d == 1 else (nb["close"] < stop))
            beyond_mid = bool((nb["close"] > mid) if d == 1 else (nb["close"] < mid))
        diags.append({
            "entry_time": fmt_full(r["entry_time"]),
            "exit_time": fmt_full(r["exit_time"]),
            "direction": r["direction"], "score": float(r["score"]),
            "risk": round(risk, 2), "box_width": r["box_width"],
            "net": r["net"], "overshoot_r": round(ov, 3),
            "overshoot_ok": bool(ov <= overshoot_max),
            "score_ok": bool(float(r["score"]) >= 80.0),
            "risk_ok": bool(risk >= 4.0),
            "inside_exit_bar": bool(inside_eb),
            "inside_next_bar": inside_nb, "beyond_mid": beyond_mid,
            "confirm": bool(inside_eb or (inside_nb and beyond_mid)),
        })
    return diags


def simulate_causal_g2(base_trades, overshoot_max=0.18, require_confirm=True,
                       window=30, size_fn=None, delay=0):
    """因果版 G2：母单评分>=80 且 Risk>=4.0；止损当根超调<=0.18R；
    次根反包确认（当根收回止损内，或次根收盘站回止损内侧并破当根实体中位）。
    复活价=确认根收盘价（delay=0：当根收回->当根收盘，次根确认->次根收盘；
    delay=1：各晚一根，第十轮口径，作敏感性对照）；复活单继承母单评分。"""
    out = []
    for r in base_trades:
        if r["exit_reason"] != "SL":
            continue
        risk = abs(r["entry_price"] - r["stop_init"])
        if r["score"] == "" or float(r["score"]) < 80.0:
            continue
        if risk < 4.0:
            continue
        d = 1 if r["direction"] == "long" else -1
        stop = r["stop_init"]
        ei = idx_of[r["exit_time"]]
        eb = bars[ei]
        ov = (stop - eb["low"]) / risk if d == 1 else (eb["high"] - stop) / risk
        if ov > overshoot_max:
            continue
        inside_eb = (eb["close"] > stop) if d == 1 else (eb["close"] < stop)
        re_idx = None
        if inside_eb:
            re_idx = ei + delay
        elif require_confirm:
            if ei + 1 >= len(bars):
                continue
            nb = bars[ei + 1]
            mid = (eb["open"] + eb["close"]) / 2.0
            inside_nb = (nb["close"] > stop) if d == 1 else (nb["close"] < stop)
            beyond_mid = (nb["close"] > mid) if d == 1 else (nb["close"] < mid)
            if inside_nb and beyond_mid:
                re_idx = ei + 1 + delay
            else:
                continue
        else:
            re_idx = ei + delay
        if re_idx >= len(bars):
            continue
        size_mult = size_fn(r) if size_fn else 1.0
        out.append(_fwd_from(r, re_idx, size_mult, float(r["score"]), window))
    return out


# ---------------- E5 Path-Defense：MAE 追踪 + 深套逃生保本 ----------------

def simulate_gated_be(bars_, atr_base_, sigs, feat_, gate_fn, mae_thr=0.70, be_on=True):
    """与 m.simulate_gated 逐行同口径，只加：持仓内 MAE 追踪；当持仓>10 根且
    MAE>=mae_thr 后价格回抽到入场价+0.18 点（覆盖手续费）时保本平仓（BE，净 0）。
    be_on=False 时必须与 simulate_gated 逐笔一字不差（对照断言用）。"""
    n = len(bars_)
    by_idx = {}
    for s in sigs:
        by_idx.setdefault(s["idx"], []).append(s)
    trades = []
    pos = None
    blocked_pos = 0; blocked_risk = 0; gated_skip = 0; half_trades = 0

    def _close_pos(i, ex, rs):
        entry = pos["entry"]
        upt = 2.0 * pos["size"]
        cost = 0.36 * pos["size"]
        gross = pos["dir"] * (ex - entry) * upt
        trades.append({
            "entry_time": bars_[pos["entry_idx"]]["time"],
            "exit_time": bars_[i]["time"],
            "direction": "long" if pos["dir"] == 1 else "short",
            "mode": pos["mode"], "track": pos["track"], "score": pos["score"],
            "box_width": round(pos["width"], 2),
            "entry_price": entry, "stop_init": pos["stop"],
            "tp1_price": "", "tp_price": pos["tp"], "tp1_hit": False,
            "exit_price": ex, "exit_reason": rs,
            "bars_held": i - pos["entry_idx"],
            "gross": round(gross, 2), "net": round(gross - cost, 2),
            "size": pos["size"],
        })

    for i in range(n):
        if pos is not None and i > pos["entry_idx"]:
            d = pos["dir"]
            hi, lw = bars_[i]["high"], bars_[i]["low"]
            # 更新 MAE（以 R 计）
            if d == 1:
                pos["mae_r"] = max(pos["mae_r"], (pos["entry"] - lw) / pos["risk"])
            else:
                pos["mae_r"] = max(pos["mae_r"], (hi - pos["entry"]) / pos["risk"])
            exited = False
            if (d == 1 and lw <= pos["stop"]) or (d == -1 and hi >= pos["stop"]):
                _close_pos(i, pos["stop"], "SL"); pos = None; exited = True
            elif (d == 1 and hi >= pos["tp"]) or (d == -1 and lw <= pos["tp"]):
                _close_pos(i, pos["tp"], "TP"); pos = None; exited = True
            elif be_on and (i - pos["entry_idx"]) > 10 and pos["mae_r"] >= mae_thr:
                be_px = pos["entry"] + d * 0.18
                if (d == 1 and hi >= be_px) or (d == -1 and lw <= be_px):
                    _close_pos(i, be_px, "BE"); pos = None; exited = True
            if exited:
                continue
        if pos is None and i in by_idx:
            s = by_idx[i][0]
            if len(by_idx[i]) > 1:
                blocked_pos += len(by_idx[i]) - 1
            entry = bars_[i]["close"]
            size, score = gate_fn(feat_, i, s, entry)
            if size == 0.0:
                gated_skip += 1
                continue
            risk = abs(entry - s["stop"])
            ab = atr_base_[i]
            if not (risk > 0 and math.isfinite(ab) and risk <= m.MAX_RISK_ATRBASE * ab):
                blocked_risk += 1
                continue
            if size == 0.5:
                half_trades += 1
            pos = {"dir": s["dir"], "entry_idx": i, "entry": entry,
                   "stop": s["stop"], "tp": s["tp"], "mode": s["mode"],
                   "track": s["track"], "width": s["width"], "size": size,
                   "score": score, "risk": risk, "mae_r": 0.0}
        elif pos is not None and i in by_idx:
            blocked_pos += len(by_idx[i])
    if pos is not None:
        i = n - 1
        _close_pos(i, bars_[i]["close"], "END")
    return trades, blocked_pos, blocked_risk, gated_skip, half_trades


def would_be_outcome(trade, from_idx, window=30):
    """一笔 BE 平仓后若继续持有（原 SL/TP）会怎样：从 from_idx+1 起模拟。"""
    d = 1 if trade["direction"] == "long" else -1
    stop = trade["stop_init"]; tp = trade["tp_price"]
    entry = trade["entry_price"]
    size = trade["size"]
    end_i = min(from_idx + window, len(bars) - 1)
    for j in range(from_idx + 1, end_i + 1):
        b = bars[j]
        if (d == 1 and b["low"] <= stop) or (d == -1 and b["high"] >= stop):
            return ("SL", round(-(abs(entry - stop) * 2.0 * size + 0.36 * size), 2))
        if (d == 1 and b["high"] >= tp) or (d == -1 and b["low"] <= tp):
            return ("TP", round((abs(tp - entry) * 2.0 * size - 0.36 * size), 2))
    last = bars[end_i]["close"]
    return ("END", round(d * (last - entry) * 2.0 * size - 0.36 * size, 2))


def touched_entry(trade):
    """止损单在持有期间是否回过入场价（从 K 线逐根核对）。"""
    ei = idx_of[trade["entry_time"]]; xi = idx_of[trade["exit_time"]]
    entry = trade["entry_price"]
    d = 1 if trade["direction"] == "long" else -1
    for j in range(ei + 1, xi + 1):
        b = bars[j]
        if (d == 1 and b["high"] >= entry) or (d == -1 and b["low"] <= entry):
            return True
    return False


# ---------------- 统计 / 写盘 ----------------

FIELDS = ["entry_time", "exit_time", "direction", "mode", "track",
          "score", "box_width", "entry_price", "stop_init", "tp1_price",
          "tp_price", "tp1_hit", "exit_price", "exit_reason",
          "bars_held", "gross", "net", "size"]


def write_trades(trades, path):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for t in trades:
            w.writerow({k: t.get(k, "") for k in FIELDS})


def report(tag, trades, extra=None):
    st = m.run_stats(tag, trades)
    n_sl = sum(1 for t in trades if t["exit_reason"] == "SL")
    n_tp = sum(1 for t in trades if t["exit_reason"] == "TP")
    n_be = sum(1 for t in trades if t["exit_reason"] == "BE")
    sl_loss = sum(t["net"] for t in trades if t["exit_reason"] == "SL")
    pos_months = sum(1 for v in st["monthly"].values() if v > 0)
    calmar = round(st["net"] / st["max_dd"], 2) if st["max_dd"] > 0 else float("inf")
    print(f"{tag:28s} n={len(trades):3d} TP={n_tp:3d} SL={n_sl:3d} BE={n_be:2d} "
          f"net={st['net']:+9.2f} PF={st['pf']:.3f} DD={st['max_dd']:.2f} "
          f"Calmar={calmar:.2f} win={st['win_rate']:.1f}% SL亏={sl_loss:.2f} "
          f"IS_PF={st['is']['pf']:.2f}(n={st['is']['trades']}) "
          f"OOS_PF={st['oos']['pf']:.2f}(n={st['oos']['trades']}) "
          f"{pos_months}/7 {extra or ''}", flush=True)
    return {"tag": tag, "net": st["net"], "pf": st["pf"], "dd": st["max_dd"],
            "calmar": calmar, "trades": len(trades), "win_rate": st["win_rate"],
            "sl": n_sl, "tp": n_tp, "be": n_be, "sl_loss": round(sl_loss, 2),
            "is_net": st["is"]["net"], "is_pf": st["is"]["pf"],
            "is_trades": st["is"]["trades"], "is_dd": st["is"]["max_dd"],
            "oos_net": st["oos"]["net"], "oos_pf": st["oos"]["pf"],
            "oos_trades": st["oos"]["trades"], "oos_dd": st["oos"]["max_dd"],
            "pos_months": pos_months,
            "monthly": {k: round(v, 2) for k, v in sorted(st["monthly"].items())},
            "pass": st["pass"]}


def combine(base_trades, reentries):
    """合并基线单与复活单（按出场时间排序），并检查时间重叠。"""
    all_tr = sorted(base_trades + reentries, key=lambda t: t["exit_time"])
    overlaps = []
    for r in reentries:
        for t in base_trades:
            if r["entry_time"] < t["exit_time"] and t["entry_time"] < r["exit_time"]:
                overlaps.append((fmt_full(r["entry_time"]), fmt_full(t["entry_time"])))
    return all_tr, overlaps


# ---------------- 主流程 ----------------

def save_variant(tag, trades, results):
    st = report(tag, trades)
    results.append(st)
    write_trades(trades, BASE + f"fixedpro-q1-ULTRA-{tag}-trades-20261108.csv")
    return st


def main():
    results = {"controls": {}, "variants": [], "combos": {},
               "g2_diagnostics": {}, "pathdefense": {}}
    # ---- controls ----
    tr_eq, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_pro_eq)
    st_eq = report("CONTROL PRO-EQ", tr_eq)
    assert abs(st_eq["net"] - 1101.51) < 0.05 and st_eq["trades"] == 81 \
        and st_eq["sl"] == 24, f"PRO-EQ control fail: {st_eq}"
    results["controls"]["PRO-EQ"] = st_eq
    tr_dyn, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_pro_dyn)
    st_dyn = report("CONTROL PRO-DYN", tr_dyn)
    assert abs(st_dyn["net"] - 1503.21) < 0.05 and st_dyn["trades"] == 81, \
        f"PRO-DYN control fail: {st_dyn}"
    results["controls"]["PRO-DYN"] = st_dyn

    # 原版 G2 对照（第十轮逻辑）：EQ + DYN
    re_orig_eq = simulate_reentry_orig(tr_eq)
    re_net_eq = round(sum(t["net"] for t in re_orig_eq), 2)
    print(f"ORIG-G2 reentries: n={len(re_orig_eq)} net={re_net_eq:+.2f} "
          f":: {[(fmt(t['entry_time']), t['direction'], t['net']) for t in re_orig_eq]}",
          flush=True)
    assert len(re_orig_eq) == 3 and abs(re_net_eq - 69.51) < 0.05, "ORIG-G2 mismatch"
    tr_eq_g2, ov1 = combine(tr_eq, re_orig_eq)
    st_eq_g2 = report("CONTROL PRO-EQ+G2", tr_eq_g2)
    assert abs(st_eq_g2["net"] - 1171.02) < 0.05 and st_eq_g2["trades"] == 84, \
        f"PRO-EQ+G2 control fail: {st_eq_g2}"
    results["controls"]["PRO-EQ+G2"] = st_eq_g2
    save_variant("control-pro-eq-g2", tr_eq_g2, results["variants"])

    def dyn_size_fn(r):
        return 1.5 if float(r["score"]) >= 80.0 else 1.0
    re_orig_dyn = simulate_reentry_orig(tr_dyn, size_fn=dyn_size_fn)
    re_net_dyn = round(sum(t["net"] for t in re_orig_dyn), 2)
    print(f"ORIG-G2-DYN reentries: n={len(re_orig_dyn)} net={re_net_dyn:+.2f}", flush=True)
    tr_dyn_g2, ov2 = combine(tr_dyn, re_orig_dyn)
    st_dyn_g2 = report("CONTROL PRO-DYN+G2", tr_dyn_g2)
    assert abs(st_dyn_g2["net"] - 1607.47) < 0.06 and st_dyn_g2["trades"] == 84, \
        f"PRO-DYN+G2 control fail: {st_dyn_g2}"
    results["controls"]["PRO-DYN+G2"] = st_dyn_g2
    save_variant("control-pro-dyn-g2", tr_dyn_g2, results["variants"])

    # ---- E1 Causal-G2 ----
    diags = g2_diagnose(tr_eq)
    results["g2_diagnostics"]["pro_eq_sl"] = diags
    print(f"G2 diagnostics: {len(diags)} SL parents; "
          f"score>=80: {sum(1 for d in diags if d['score_ok'])}; "
          f"overshoot<=0.18: {sum(1 for d in diags if d['overshoot_ok'])}; "
          f"confirm: {sum(1 for d in diags if d['confirm'])}; "
          f"all-three: {sum(1 for d in diags if d['score_ok'] and d['risk_ok'] and d['overshoot_ok'] and d['confirm'])}",
          flush=True)
    for d in diags:
        if d["score_ok"] and d["overshoot_ok"]:
            print(f"  G2-cand {d['exit_time']} {d['direction']} score={d['score']} "
                  f"risk={d['risk']} ov={d['overshoot_r']} inside_eb={d['inside_exit_bar']} "
                  f"inside_nb={d['inside_next_bar']} beyond_mid={d['beyond_mid']} "
                  f"net={d['net']:+.2f}", flush=True)
    re_c = simulate_causal_g2(tr_eq)
    print(f"Causal-G2: n={len(re_c)} net={sum(t['net'] for t in re_c):+.2f} "
          f":: {[(fmt(t['entry_time']), t['direction'], t['exit_reason'], t['net']) for t in re_c]}",
          flush=True)
    tr_c, ovc = combine(tr_eq, re_c)
    save_variant("causal-g2", tr_c, results["variants"])
    results["combos"]["causal-g2-overlaps"] = ovc
    re_c_late = simulate_causal_g2(tr_eq, delay=1)
    print(f"Causal-G2 late1 (one bar later): n={len(re_c_late)} "
          f"net={sum(t['net'] for t in re_c_late):+.2f}", flush=True)
    tr_c_late, _ = combine(tr_eq, re_c_late)
    save_variant("causal-g2-late1", tr_c_late, results["variants"])
    re_c2 = simulate_causal_g2(tr_eq, require_confirm=False)
    print(f"Causal-G2 overshoot-only: n={len(re_c2)} "
          f"net={sum(t['net'] for t in re_c2):+.2f}", flush=True)
    tr_c2, _ = combine(tr_eq, re_c2)
    save_variant("causal-g2-overshoot-only", tr_c2, results["variants"])
    re_c3 = simulate_causal_g2(tr_eq, overshoot_max=0.25)
    print(f"Causal-G2 overshoot<=0.25: n={len(re_c3)} "
          f"net={sum(t['net'] for t in re_c3):+.2f}", flush=True)
    tr_c3, _ = combine(tr_eq, re_c3)
    save_variant("causal-g2-overshoot025", tr_c3, results["variants"])
    re_cd = simulate_causal_g2(tr_dyn, size_fn=dyn_size_fn)
    tr_cd, _ = combine(tr_dyn, re_cd)
    save_variant("causal-g2-dyn", tr_cd, results["variants"])

    # ---- E2 T-Gate ----
    tr_tg_c, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_tgate_eq(code=True))
    save_variant("tgate-code", tr_tg_c, results["variants"])
    tr_tg_t, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_tgate_eq(code=False))
    save_variant("tgate-text", tr_tg_t, results["variants"])
    # 豁免口径对照：评分>=95 豁免同时覆盖 12 时窗口（提案文字的另一种读法）
    def gate_tgate_fullexempt(code=True, **kw):
        def g(feat, i, sig, entry):
            if not _pro_pass(feat, i, sig, entry, **kw):
                return (0.0, "")
            sc = _pro_score(sig)
            if sc >= 95:
                return (1.0, sc)
            if _tgate_block(i, sc, code):
                return (0.0, "")
            return (1.0, sc)
        return g
    tr_tg_cf, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat,
                                    gate_tgate_fullexempt(code=True))
    save_variant("tgate-code-fullexempt", tr_tg_cf, results["variants"])
    tr_tg_tf, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat,
                                    gate_tgate_fullexempt(code=False))
    save_variant("tgate-text-fullexempt", tr_tg_tf, results["variants"])

    # ---- E3 V-Sizing ----
    tr_vs_c, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_vsizing(code=True))
    save_variant("vsizing-code", tr_vs_c, results["variants"])
    tr_vs_t, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_vsizing(code=False))
    save_variant("vsizing-text", tr_vs_t, results["variants"])

    # ---- E4 rbr 0.20 ----
    tr_rbr, *_ = m.simulate_gated(
        bars, atr_base, q1_sigs, feat,
        lambda f, i, s, e: gate_pro_eq(f, i, s, e, short_rbr_max=0.20))
    save_variant("rbr020", tr_rbr, results["variants"])
    cut = [t for t in tr_eq if t["entry_time"] not in {x["entry_time"] for x in tr_rbr}]
    print(f"rbr020 cut {len(cut)} trades vs PRO-EQ: "
          f"{[(fmt(t['entry_time']), t['direction'], t['score'], t['box_width'], t['net']) for t in cut]}",
          flush=True)
    results["combos"]["rbr020_cut"] = [
        {"entry_time": fmt_full(t["entry_time"]), "direction": t["direction"],
         "score": t["score"], "box_width": t["box_width"], "net": t["net"],
         "exit_reason": t["exit_reason"]} for t in cut]

    # ---- E5 Path-Defense ----
    tr_be_off, *_ = simulate_gated_be(bars, atr_base, q1_sigs, feat, gate_pro_eq,
                                      be_on=False)
    assert len(tr_be_off) == len(tr_eq) and all(
        a["entry_time"] == b["entry_time"] and a["exit_time"] == b["exit_time"]
        and a["net"] == b["net"] for a, b in zip(tr_be_off, tr_eq)), \
        "BE-off control != PRO-EQ"
    print("BE-off control == PRO-EQ trade-by-trade OK", flush=True)
    sl_trades = [t for t in tr_eq if t["exit_reason"] == "SL"]
    touched = [t for t in sl_trades if touched_entry(t)]
    print(f"E5 check: {len(sl_trades)} SL parents; touched entry after entry: "
          f"{len(touched)} (net sum {sum(t['net'] for t in touched):+.2f})", flush=True)
    results["pathdefense"]["sl_touched_entry"] = len(touched)
    results["pathdefense"]["sl_touched_entry_list"] = [
        {"entry_time": fmt_full(t["entry_time"]), "direction": t["direction"],
         "score": t["score"], "net": t["net"]} for t in touched]
    for thr in (0.70, 0.80, 0.90):
        tr_be, *_ = simulate_gated_be(bars, atr_base, q1_sigs, feat, gate_pro_eq,
                                      mae_thr=thr, be_on=True)
        tag = f"pathdefense-mae{int(thr * 100)}"
        st_be = save_variant(tag, tr_be, results["variants"])
        be_trades = [t for t in tr_be if t["exit_reason"] == "BE"]
        wb = []
        saved = 0.0; lost = 0.0
        for t in be_trades:
            xi = idx_of[t["exit_time"]]
            outcome, wb_net = would_be_outcome(t, xi)
            if outcome == "SL":
                saved += -wb_net
            elif outcome == "TP":
                lost += wb_net
            wb.append({"entry_time": fmt_full(t["entry_time"]),
                       "exit_time": fmt_full(t["exit_time"]),
                       "direction": t["direction"], "score": t["score"],
                       "would_be": outcome, "would_be_net": wb_net})
        print(f"  {tag}: BE={len(be_trades)} would-be SL saved={saved:.2f} "
              f"would-be TP lost={lost:.2f}", flush=True)
        results["pathdefense"][tag] = {"be_trades": wb, "saved": round(saved, 2),
                                       "lost": round(lost, 2)}

    # ---- E6 Regime-TP ----
    for tp_r, tag in ((2.0, "regime-tp20"), (1.8, "regime-tp18")):
        tr_rt, *_ = m.simulate_gated(bars, atr_base, regime_tp_sigs(tp_r), feat,
                                     gate_pro_eq)
        save_variant(tag, tr_rt, results["variants"])
    tr_rt_d, *_ = m.simulate_gated(bars, atr_base, regime_tp_sigs(2.0), feat,
                                   gate_pro_dyn)
    save_variant("regime-tp20-dyn", tr_rt_d, results["variants"])

    # ---- 组合 ----
    def gate_ultra_a_nog2(feat, i, sig, entry):
        if not _pro_pass(feat, i, sig, entry, short_rbr_max=0.20):
            return (0.0, "")
        sc = _pro_score(sig)
        if _tgate_block(i, sc, True):
            return (0.0, "")
        return (1.0, sc)

    def gate_ultra_b_nog2(feat, i, sig, entry, rbr_max=0.25):
        if not _pro_pass(feat, i, sig, entry, short_rbr_max=rbr_max):
            return (0.0, "")
        sc = _pro_score(sig)
        if _tgate_block(i, sc, True):
            return (0.0, "")
        risk = _risk(entry, sig)
        size = 1.5 if (sc >= 80.0 and risk <= 12.5) else 1.0
        return (size, sc)

    def vsizing_size_fn(r):
        risk = abs(r["entry_price"] - r["stop_init"])
        return 1.5 if (float(r["score"]) >= 80.0 and risk <= 12.5) else 1.0

    tr_a_base, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_ultra_a_nog2)
    st_a_base = report("ULTRA-A base (no G2)", tr_a_base)
    re_a = simulate_causal_g2(tr_a_base)
    print(f"ULTRA-A Causal-G2: n={len(re_a)} "
          f"net={sum(t['net'] for t in re_a):+.2f} "
          f":: {[(fmt(t['entry_time']), t['direction'], t['exit_reason'], t['net']) for t in re_a]}",
          flush=True)
    tr_a, ov_a = combine(tr_a_base, re_a)
    st_a = save_variant("ultra-a", tr_a, results["variants"])
    results["combos"]["ULTRA-A"] = {"base": st_a_base, "combined": st_a,
                                    "g2_n": len(re_a),
                                    "g2_net": round(sum(t["net"] for t in re_a), 2),
                                    "overlaps": ov_a}

    tr_b_base, *_ = m.simulate_gated(bars, atr_base, q1_sigs, feat, gate_ultra_b_nog2)
    st_b_base = report("ULTRA-B base (no G2)", tr_b_base)
    re_b = simulate_causal_g2(tr_b_base, size_fn=vsizing_size_fn)
    print(f"ULTRA-B Causal-G2: n={len(re_b)} "
          f"net={sum(t['net'] for t in re_b):+.2f} "
          f":: {[(fmt(t['entry_time']), t['direction'], t['exit_reason'], t['net']) for t in re_b]}",
          flush=True)
    tr_b, ov_b = combine(tr_b_base, re_b)
    st_b = save_variant("ultra-b", tr_b, results["variants"])
    results["combos"]["ULTRA-B"] = {"base": st_b_base, "combined": st_b,
                                    "g2_n": len(re_b),
                                    "g2_net": round(sum(t['net'] for t in re_b), 2),
                                    "overlaps": ov_b}

    tr_br_base, *_ = m.simulate_gated(
        bars, atr_base, q1_sigs, feat,
        lambda f, i, s, e: gate_ultra_b_nog2(f, i, s, e, rbr_max=0.20))
    st_br_base = report("ULTRA-B+rbr base (no G2)", tr_br_base)
    re_br = simulate_causal_g2(tr_br_base, size_fn=vsizing_size_fn)
    tr_br, ov_br = combine(tr_br_base, re_br)
    st_br = save_variant("ultra-b-rbr", tr_br, results["variants"])
    results["combos"]["ULTRA-B+rbr"] = {"base": st_br_base, "combined": st_br,
                                        "g2_n": len(re_br),
                                        "g2_net": round(sum(t["net"] for t in re_br), 2),
                                        "overlaps": ov_br}

    with open(BASE + "fixedpro-q1-ULTRA-summary-20261108.json", "w") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    print("SUMMARY JSON written", flush=True)


if __name__ == "__main__":
    main()
