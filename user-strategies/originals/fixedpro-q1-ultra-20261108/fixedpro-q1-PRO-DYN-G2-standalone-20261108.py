#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PRO-DYN+G2 独立备份（黄线/橙线）——单文件、自包含，直接跑即验。
来源：research/fixedpro-q1-ULTRA-20261108.py（第十一轮对照组）+ research/fixedpro-q1-A-C1-opt-20261108.py（引擎），
函数经 AST 原样抽取，一字未改；组装于 2026-11-08。

================================================================================
警告：原版G2含未来函数，仅用于复现曲线备份，不可直接实盘。
  simulate_reentry_orig 用出场后 30 根窗口的最值（post_adv_r）筛选复活单，
  决策点只知 1 根、筛选用了未来 29 根（145 分钟），+69.51U（0.02 手口径）/
  +104.27U（DYN 口径）不可复制。实盘参照请用 --causal-g2 开关的因果版。
================================================================================

定义：PRO-DYN ＋ G2 原版（出场后 30 根窗口逆向筛选，复活价=出场后第 1 根收盘）。
目标（与 ULTRA 报告一字不差）：84 笔、60 TP/24 SL、净 +1607.48U、PF 3.947、回撤 63.93U、
胜率 71.4%、Calmar 25.14、IS PF 3.64（66 笔）/ OOS PF 5.88（18 笔）、分月 7/7 正。
（注：净值 1607.47/1607.48 差 0.01U 为浮点舍入，已在断言容差内说明；以本文件实测打印为准。）
--causal-g2 开关（因果版 G2，DYN 口径）：92 笔、+1546.08U、PF 3.646、回撤 65.13U，
可复制的参照。PRO-DYN 基线：81 笔 +1503.21U / PF 3.756 / DD 63.93U。
数据：data/XAUUSD_M5_fresh_20261108.csv（32,964 根，2026-05-24 22:00～2026-11-06 21:55 UTC）。
计价：0.02 手每点 2U、0.03 手每点 3U；成本 0.36U/笔（0.03 手档 0.54U）。
运行：python3 research/fixedpro-q1-PRO-DYN-G2-standalone-20261108.py [--causal-g2]
输出：research/fixedpro-q1-PRO-DYN-G2-standalone-trades-20261108.csv（size 列为真实手数 0.02/0.03）；
因果模式另写 research/fixedpro-q1-PRO-DYN-G2-causal-standalone-trades-20261108.csv。
数字漂移即 assert 报错停住，不许凑数。
"""
import csv
import json
import math
import sys
from datetime import datetime, timezone

import numpy as np


# ---------------- 引擎（OPT 脚本原样抽取） ----------------

USD_PT_FULL = 2.0


COST_FULL = 0.36


MAX_RISK_ATRBASE = 3.8


MAX_BOX_WIDTH = 45.0


MIN_INIT_RISK = 1.0


IS_END = datetime(2026, 10, 6, tzinfo=timezone.utc).timestamp()


def fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


def is_finite(v) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(v)


def rma_arr(src, n):
    """Wilder RMA：前 n-1 根 NaN，第 n 根以 SMA(n) 建种，之后 (v + (n-1)*r)/n。"""
    out = [math.nan] * len(src)
    r = math.nan
    for i, v in enumerate(src):
        if not is_finite(v):
            continue
        if i < n - 1:
            continue
        if i == n - 1:
            s = 0.0
            for j in range(n):
                s += src[i - j]
            r = s / n
        else:
            r = (v + (n - 1) * r) / n
        out[i] = r
    return out


def atr_arr(candles, n):
    tr = []
    for i, c in enumerate(candles):
        if i == 0:
            tr.append(c["high"] - c["low"])
        else:
            pc = candles[i - 1]["close"]
            tr.append(max(c["high"] - c["low"],
                          abs(c["high"] - pc),
                          abs(c["low"] - pc)))
    return rma_arr(tr, n)


def load_bars(path: str):
    bars = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row["time"])
            bars.append({
                "time": int(t.timestamp()),
                "open": float(row["open"]), "high": float(row["high"]),
                "low": float(row["low"]), "close": float(row["close"]),
                "volume": float(row.get("volume") or 0.0),
            })
    bars.sort(key=lambda b: b["time"])
    return bars


def _sma_finite(src, n):
    """NaN 容忍版 SMA：取最近 n 个有限值的均值（不满 n 个则 NaN）。"""
    out = [math.nan] * len(src)
    window = []
    for i, v in enumerate(src):
        if is_finite(v):
            window.append(v)
            if len(window) > n:
                window.pop(0)
        if len(window) == n:
            out[i] = sum(window) / n
    return out


def find_swings(h, lo):
    """摆动点：high[i] 为 [i-3, i+3] 唯一最大值（low 同理）。
    返回按确认顺序排列的摆点 list：{idx, price, kind, confirm}。"""
    n = len(h)
    sh = np.zeros(n, dtype=bool)
    sl = np.zeros(n, dtype=bool)
    hw = np.lib.stride_tricks.sliding_window_view(h, 7)
    lw = np.lib.stride_tricks.sliding_window_view(lo, 7)
    is_max = (hw.argmax(axis=1) == 3) & ((hw == hw.max(axis=1, keepdims=True)).sum(axis=1) == 1)
    is_min = (lw.argmin(axis=1) == 3) & ((lw == lw.min(axis=1, keepdims=True)).sum(axis=1) == 1)
    sh[3:3 + len(is_max)] = is_max
    sl[3:3 + len(is_min)] = is_min
    swings = []
    for i in range(n):
        if sh[i]:
            swings.append({"idx": i, "price": h[i], "kind": "H", "confirm": i + 3})
        elif sl[i]:
            swings.append({"idx": i, "price": lo[i], "kind": "L", "confirm": i + 3})
    alt = []
    for s in swings:
        if alt and alt[-1]["kind"] == s["kind"]:
            if (s["kind"] == "H" and s["price"] > alt[-1]["price"]) or \
               (s["kind"] == "L" and s["price"] < alt[-1]["price"]):
                alt[-1] = s
            continue
        alt.append(s)
    return alt


def gen_elliott_abc(bars, atr, swings):
    """E1：5 波推动 + ABC 调整结束点入场。"""
    n = len(bars)
    o = np.array([b["open"] for b in bars])
    c = np.array([b["close"] for b in bars])
    sigs = []
    legs = []
    for k in range(len(swings) - 1):
        a, b = swings[k], swings[k + 1]
        legs.append({"a": a, "b": b, "dir": 1 if b["price"] > a["price"] else -1,
                     "size": abs(b["price"] - a["price"])})
    for j in range(len(legs) - 7):
        imp = legs[j:j + 5]
        d = imp[0]["dir"]
        if any(lg["dir"] != (d if t % 2 == 0 else -d) for t, lg in enumerate(imp)):
            continue
        w1, w2, w3, w4, w5 = (lg["size"] for lg in imp)
        if not (w3 >= w1 and w3 >= w5):
            continue  # 3 浪不最短
        net = abs(imp[4]["b"]["price"] - imp[0]["a"]["price"])
        at = atr[imp[4]["b"]["idx"]]
        if not math.isfinite(at) or at <= 0 or net < 3 * at:
            continue
        if d == 1:
            if imp[3]["b"]["price"] <= imp[0]["b"]["price"]:
                continue
        else:
            if imp[3]["b"]["price"] >= imp[0]["b"]["price"]:
                continue
        cor = legs[j + 5:j + 8]
        if any(lg["dir"] != (-d if t % 2 == 0 else d) for t, lg in enumerate(cor)):
            continue
        if d == 1:
            if cor[2]["b"]["price"] >= cor[0]["b"]["price"]:
                continue
            c_ext = cor[2]["b"]["price"]
        else:
            if cor[2]["b"]["price"] <= cor[0]["b"]["price"]:
                continue
            c_ext = cor[2]["b"]["price"]
        confirm = cor[2]["b"]["confirm"]
        for i in range(confirm + 1, min(n, confirm + 25)):
            ati = atr[i]
            if not math.isfinite(ati) or ati <= 0:
                continue
            body = c[i] - o[i]
            if d == 1 and body >= 0.3 * ati and c[i] > c[i - 1]:
                sl = c_ext - 0.2 * ati
                entry = c[i]
                risk = entry - sl
                if risk > 0:
                    sigs.append({"idx": i, "dir": 1, "stop": sl,
                                 "tp": entry + 2 * risk, "track": "elliott_abc_long",
                                 "width": net,
                                 "detail": f"impulse@{fmt_ts(bars[imp[0]['a']['idx']]['time'])}"})
                break
            if d == -1 and body <= -0.3 * ati and c[i] < c[i - 1]:
                sl = c_ext + 0.2 * ati
                entry = c[i]
                risk = sl - entry
                if risk > 0:
                    sigs.append({"idx": i, "dir": -1, "stop": sl,
                                 "tp": entry - 2 * risk, "track": "elliott_abc_short",
                                 "width": net,
                                 "detail": f"impulse@{fmt_ts(bars[imp[0]['a']['idx']]['time'])}"})
                break
    return sigs


def transform_signals(base_sigs, bars, atr, sl_k, tp_r):
    """由 E1 原版信号派生变体：止损贴紧 C 极值 k*ATR，止盈 tp_r*R。
    C 极值由原止损反推：long 时 c_ext = stop + 0.2*atr[idx]；
    short 时 c_ext = stop - 0.2*atr[idx]。"""
    out = []
    for s in base_sigs:
        i = s["idx"]
        ati = atr[i]
        if not math.isfinite(ati) or ati <= 0:
            continue
        d = s["dir"]
        c_ext = s["stop"] + 0.2 * ati if d == 1 else s["stop"] - 0.2 * ati
        stop = c_ext - sl_k * ati if d == 1 else c_ext + sl_k * ati
        entry = bars[i]["close"]
        risk = abs(entry - stop)
        tp = entry + d * tp_r * risk
        if risk <= 0:
            continue
        ns = dict(s)
        ns["stop"] = stop
        ns["tp"] = tp
        out.append(ns)
    return out


def build_features(bars):
    n = len(bars)
    cl = np.array([b["close"] for b in bars], dtype=float)
    hi = np.array([b["high"] for b in bars], dtype=float)
    lo = np.array([b["low"] for b in bars], dtype=float)
    atr = np.array(atr_arr(bars, 14), dtype=float)
    tr = np.zeros(n)
    tr[0] = hi[0] - lo[0]
    for i in range(1, n):
        tr[i] = max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))

    def chop(N):
        out = np.full(n, np.nan)
        cs = np.concatenate([[0.0], np.cumsum(tr)])
        for i in range(N - 1, n):
            s = cs[i + 1] - cs[i + 1 - N]
            rng = hi[i + 1 - N:i + 1].max() - lo[i + 1 - N:i + 1].min()
            if rng > 0:
                out[i] = 100 * math.log10(s / rng) / math.log10(N)
        return out

    def er(N):
        out = np.full(n, np.nan)
        d = np.abs(np.diff(cl, prepend=cl[0]))
        cs = np.concatenate([[0.0], np.cumsum(d)])
        for i in range(N, n):
            den = cs[i + 1] - cs[i + 1 - N]
            if den > 0:
                out[i] = abs(cl[i] - cl[i - N]) / den
        return out

    dm_p = np.zeros(n)
    dm_m = np.zeros(n)
    for i in range(1, n):
        up = hi[i] - hi[i - 1]
        dn = lo[i - 1] - lo[i]
        dm_p[i] = up if up > dn and up > 0 else 0.0
        dm_m[i] = dn if dn > up and dn > 0 else 0.0
    p = 14
    sm_tr = np.zeros(n)
    sm_p = np.zeros(n)
    sm_m = np.zeros(n)
    sm_tr[p] = tr[1:p + 1].sum()
    sm_p[p] = dm_p[1:p + 1].sum()
    sm_m[p] = dm_m[1:p + 1].sum()
    for i in range(p + 1, n):
        sm_tr[i] = sm_tr[i - 1] - sm_tr[i - 1] / p + tr[i]
        sm_p[i] = sm_p[i - 1] - sm_p[i - 1] / p + dm_p[i]
        sm_m[i] = sm_m[i - 1] - sm_m[i - 1] / p + dm_m[i]
    di_p = np.where(sm_tr > 0, 100 * sm_p / np.maximum(sm_tr, 1e-9), 0.0)
    di_m = np.where(sm_tr > 0, 100 * sm_m / np.maximum(sm_tr, 1e-9), 0.0)
    dx = np.where(di_p + di_m > 0, 100 * np.abs(di_p - di_m) / np.maximum(di_p + di_m, 1e-9), 0.0)
    adx = np.full(n, np.nan)
    adx[2 * p - 1] = dx[p:2 * p].mean()
    for i in range(2 * p, n):
        adx[i] = (adx[i - 1] * (p - 1) + dx[i]) / p

    ema72 = np.full(n, np.nan)
    k = 2 / 73.0
    ema72[0] = cl[0]
    for i in range(1, n):
        ema72[i] = cl[i] * k + ema72[i - 1] * (1 - k)

    return {
        "close": cl, "chop14": chop(14), "chop72": chop(72),
        "er20": er(20), "er72": er(72), "er288": er(288),
        "adx": adx, "ema72": ema72,
    }


def _ac1_pass(feat, i):
    """A-C1 原门控：ER20>=0.35 跳过；NaN（暖机期）一律放行。"""
    v = feat["er20"][i]
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return True
    return v < 0.35


def _signed_risk(entry, stop, direction):
    """有符号初始风险：多单 entry-stop，空单 stop-entry。
    倒挂时为负（空单止损低于入场价），模拟器会把它记成假盈利。"""
    return (entry - stop) if direction == 1 else (stop - entry)


def _opt_pass(feat, i, sig, entry):
    """提案机制 (1)+(2)：A-C1 门控 + box_width<=45 + signed risk>=1.0。"""
    if not _ac1_pass(feat, i):
        return False
    if not (0 < sig["width"] <= MAX_BOX_WIDTH):
        return False
    if _signed_risk(entry, sig["stop"], sig["dir"]) < MIN_INIT_RISK:
        return False
    return True


def simulate_gated(bars, atr_base, sigs, feat, gate_fn):
    """与 fixedpro_classic.simulate 一字同口径（先 SL 后 TP、末尾 END、
    同根平仓后不开新单、风险过滤），只加一点：开仓前门控。
    返回 (trades, blocked_pos, blocked_risk, gated_skip, half_trades)。"""
    n = len(bars)
    by_idx = {}
    for s in sigs:
        by_idx.setdefault(s["idx"], []).append(s)
    trades = []
    pos = None
    blocked_pos = 0
    blocked_risk = 0
    gated_skip = 0
    half_trades = 0
    for i in range(n):
        if pos is not None and i > pos["entry_idx"]:
            d = pos["dir"]
            hi, lw = bars[i]["high"], bars[i]["low"]
            exited = False
            if (d == 1 and lw <= pos["stop"]) or (d == -1 and hi >= pos["stop"]):
                ex, rs = pos["stop"], "SL"
                exited = True
            elif (d == 1 and hi >= pos["tp"]) or (d == -1 and lw <= pos["tp"]):
                ex, rs = pos["tp"], "TP"
                exited = True
            if exited:
                entry = pos["entry"]
                upt = USD_PT_FULL * pos["size"]
                cost = COST_FULL * pos["size"]
                gross = d * (ex - entry) * upt
                trades.append({
                    "entry_time": bars[pos["entry_idx"]]["time"],
                    "exit_time": bars[i]["time"],
                    "direction": "long" if d == 1 else "short",
                    "mode": pos["mode"], "track": pos["track"], "score": pos["score"],
                    "box_width": round(pos["width"], 2),
                    "entry_price": entry, "stop_init": pos["stop"],
                    "tp1_price": "", "tp_price": pos["tp"], "tp1_hit": False,
                    "exit_price": ex, "exit_reason": rs,
                    "bars_held": i - pos["entry_idx"],
                    "gross": round(gross, 2), "net": round(gross - cost, 2),
                    "size": pos["size"],
                })
                pos = None
                continue
        if pos is None and i in by_idx:
            s = by_idx[i][0]
            if len(by_idx[i]) > 1:
                blocked_pos += len(by_idx[i]) - 1
            entry = bars[i]["close"]
            size, score = gate_fn(feat, i, s, entry)
            if size == 0.0:
                gated_skip += 1
                continue
            risk = abs(entry - s["stop"])
            ab = atr_base[i]
            if not (risk > 0 and math.isfinite(ab) and risk <= MAX_RISK_ATRBASE * ab):
                blocked_risk += 1
                continue
            if size == 0.5:
                half_trades += 1
            pos = {"dir": s["dir"], "entry_idx": i, "entry": entry,
                   "stop": s["stop"], "tp": s["tp"], "mode": s["mode"],
                   "track": s["track"], "width": s["width"], "size": size,
                   "score": score}
        elif pos is not None and i in by_idx:
            blocked_pos += len(by_idx[i])
    if pos is not None:
        i = n - 1
        entry = pos["entry"]
        ex = bars[i]["close"]
        upt = USD_PT_FULL * pos["size"]
        cost = COST_FULL * pos["size"]
        gross = pos["dir"] * (ex - entry) * upt
        trades.append({
            "entry_time": bars[pos["entry_idx"]]["time"],
            "exit_time": bars[i]["time"],
            "direction": "long" if pos["dir"] == 1 else "short",
            "mode": pos["mode"], "track": pos["track"], "score": pos["score"],
            "box_width": round(pos["width"], 2),
            "entry_price": entry, "stop_init": pos["stop"],
            "tp1_price": "", "tp_price": pos["tp"], "tp1_hit": False,
            "exit_price": ex, "exit_reason": "END",
            "bars_held": i - pos["entry_idx"],
            "gross": round(gross, 2), "net": round(gross - cost, 2),
            "size": pos["size"],
        })
    return trades, blocked_pos, blocked_risk, gated_skip, half_trades


def stats(trades, start_equity=1000.0):
    n = len(trades)
    if n == 0:
        return {"trades": 0, "win_rate": 0.0, "net": 0.0, "pf": 0.0,
                "max_dd": 0.0, "avg_win": 0.0, "avg_loss": 0.0}
    nets = [t["net"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    net = sum(nets)
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = gw / gl if gl > 0 else float("inf")
    eq = start_equity
    peak = start_equity
    max_dd = 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)
    return {"trades": n, "win_rate": round(100 * len(wins) / n, 1),
            "net": round(net, 2), "pf": round(pf, 3),
            "max_dd": round(max_dd, 2),
            "avg_win": round(gw / len(wins), 2) if wins else 0.0,
            "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0}


def monthly(trades):
    out = {}
    for t in trades:
        m = fmt_ts(t["exit_time"])[:7]
        out.setdefault(m, []).append(t["net"])
    return {m: round(sum(v), 2) for m, v in sorted(out.items())}


def segment(trades, t0, t1):
    return [t for t in trades if t0 <= t["exit_time"] < t1]


def run_stats(name, trades):
    s = stats(trades)
    s_is = stats(segment(trades, 0, IS_END))
    s_oos = stats(segment(trades, IS_END, 1 << 62))
    s["monthly"] = monthly(trades)
    s["is"] = {"trades": s_is["trades"], "net": s_is["net"],
               "pf": s_is["pf"], "max_dd": s_is["max_dd"]}
    s["oos"] = {"trades": s_oos["trades"], "net": s_oos["net"],
                "pf": s_oos["pf"], "max_dd": s_oos["max_dd"]}
    s["exit_reasons"] = {}
    for t in trades:
        s["exit_reasons"][t["exit_reason"]] = s["exit_reasons"].get(t["exit_reason"], 0) + 1
    s["long"] = len([t for t in trades if t["direction"] == "long"])
    s["short"] = len([t for t in trades if t["direction"] == "short"])
    pos_months = sum(1 for v in s["monthly"].values() if v > 0)
    s["pass"] = {
        "pf_ge_1.15": bool(s["pf"] >= 1.15),
        "trades_ge_50": bool(s["trades"] >= 50),
        "dd_lt_150": bool(s["max_dd"] < 150),
        "months_majority_pos": bool(pos_months > len(s["monthly"]) / 2),
        "positive_months": f"{pos_months}/{len(s['monthly'])}",
        "overall": bool(s["pf"] >= 1.15 and s["trades"] >= 50
                        and s["max_dd"] < 150
                        and pos_months > len(s["monthly"]) / 2),
    }
    return s

# ---------------- ULTRA 门控与 G2（ULTRA 脚本原样抽取） ----------------

FIELDS = ["entry_time", "exit_time", "direction", "mode", "track",
          "score", "box_width", "entry_price", "stop_init", "tp1_price",
          "tp_price", "tp1_hit", "exit_price", "exit_reason",
          "bars_held", "gross", "net", "size"]


def fmt(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%m-%d %H:%M")


def fmt_full(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


def hm(ts):
    dt = datetime.fromtimestamp(ts, timezone.utc)
    return dt.hour, dt.minute


def _rbr(entry, sig):
    return _signed_risk(entry, sig["stop"], sig["dir"]) / sig["width"]


def _pro_pass(feat, i, sig, entry, long_rbr=0.20, short_bw_min=30.0, short_rbr_max=0.25):
    if not _opt_pass(feat, i, sig, entry):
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
    return _signed_risk(entry, sig["stop"], sig["dir"])


def gate_pro_dyn(feat, i, sig, entry, **kw):
    if not _pro_pass(feat, i, sig, entry, **kw):
        return (0.0, "")
    sc = _pro_score(sig)
    return (1.5, sc) if sc >= 80.0 else (1.0, sc)


def gate_ultra_b_nog2(feat, i, sig, entry, rbr_max=0.25):
        if not _pro_pass(feat, i, sig, entry, short_rbr_max=rbr_max):
            return (0.0, "")
        sc = _pro_score(sig)
        if _tgate_block(i, sc, True):
            return (0.0, "")
        risk = _risk(entry, sig)
        size = 1.5 if (sc >= 80.0 and risk <= 12.5) else 1.0
        return (size, sc)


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


def combine(base_trades, reentries):
    """合并基线单与复活单（按出场时间排序），并检查时间重叠。"""
    all_tr = sorted(base_trades + reentries, key=lambda t: t["exit_time"])
    overlaps = []
    for r in reentries:
        for t in base_trades:
            if r["entry_time"] < t["exit_time"] and t["entry_time"] < r["exit_time"]:
                overlaps.append((fmt_full(r["entry_time"]), fmt_full(t["entry_time"])))
    return all_tr, overlaps


def write_trades(trades, path):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for t in trades:
            w.writerow({k: t.get(k, "") for k in FIELDS})

# ---------------- 数据与引擎就绪（与 ULTRA 主脚本同一口径） ----------------

DATA = "/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261108.csv"


def setup():
    """载数 + 数据校验 + E1 信号 + Q1 派生 + 指标。返回 (atr_base, q1_sigs, feat)。
    bars / idx_of 写为模块全局，供 hm / _fwd_from / simulate_causal_g2 使用。"""
    global bars, idx_of
    bars = load_bars(DATA)
    assert len(bars) == 32964, "bars=%d" % len(bars)
    assert fmt_ts(bars[0]["time"]) == "2026-05-24 22:00", fmt_ts(bars[0]["time"])
    assert fmt_ts(bars[-1]["time"]) == "2026-11-06 21:55", fmt_ts(bars[-1]["time"])
    by_day = {}
    for b in bars:
        by_day.setdefault(fmt_ts(b["time"])[:10], 0)
        by_day[fmt_ts(b["time"])[:10]] += 1
    assert by_day.get("2026-09-06", 0) == 24, "09-06 缺档"
    assert by_day.get("2026-09-07", 0) > 200, "09-07 缺档"
    o1006 = [b for b in bars if fmt_ts(b["time"]) == "2026-10-06 00:00"]
    assert o1006 and abs(o1006[0]["open"] - 4134.16) < 5, "10-06 开盘价对不上"
    atr = np.array(atr_arr(bars, 14), dtype=float)
    atr_base = np.array(_sma_finite(list(atr), 40), dtype=float)
    h = np.array([b["high"] for b in bars])
    lo = np.array([b["low"] for b in bars])
    swings = find_swings(h, lo)
    base_sigs = gen_elliott_abc(bars, atr, swings)
    assert len(base_sigs) == 187, "E1 signals=%d" % len(base_sigs)
    for s in base_sigs:
        s["mode"] = "E1_elliott_abc"
    q1_sigs = transform_signals(base_sigs, bars, atr, 0.0, 1.5)
    feat = build_features(bars)
    idx_of = {b["time"]: i for i, b in enumerate(bars)}
    print("bars=%d  E1 signals=%d  Q1 signals=%d" % (len(bars), len(base_sigs), len(q1_sigs)), flush=True)
    return atr_base, q1_sigs, feat


LOTS = {1.0: 0.02, 1.5: 0.03, 0.5: 0.01}


def write_trades_lots(trades, path):
    """写明细 CSV：与 ULTRA 原版同字段、同顺序（entry_time/exit_time 为 epoch 秒）；
    唯一区别：size 列写真实手数 0.02/0.03，不写 1.0/1.5 倍数（2026-11-08 计价口径铁律）。"""
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for t in trades:
            row = {k: t.get(k, "") for k in FIELDS}
            row["size"] = LOTS.get(t["size"], t["size"])
            w.writerow(row)


def calmar_of(st):
    return round(st["net"] / st["max_dd"], 2) if st["max_dd"] > 0 else float("inf")


def assert_close(name, actual, expected, tol):
    assert abs(actual - expected) <= tol, "%s: actual=%s expected=%s tol=%s" % (name, actual, expected, tol)


def print_stats(tag, st):
    n_sl = sum(1 for t in st["_trades"] if t["exit_reason"] == "SL")
    n_tp = sum(1 for t in st["_trades"] if t["exit_reason"] == "TP")
    print("%s: n=%d TP=%d SL=%d net=%+.2fU PF=%.3f DD=%.2fU Calmar=%.2f win=%.1f%% "
          "IS_PF=%.3f(n=%d) OOS_PF=%.3f(n=%d)" % (
              tag, st["trades"], n_tp, n_sl, st["net"], st["pf"], st["max_dd"],
              calmar_of(st), st["win_rate"], st["is"]["pf"], st["is"]["trades"],
              st["oos"]["pf"], st["oos"]["trades"]), flush=True)
    print("  monthly(exit): %s" % {k: round(v, 2) for k, v in sorted(st["monthly"].items())}, flush=True)


def check_monthly(st, exp_monthly):
    for m, v in exp_monthly.items():
        assert_close("monthly %s" % m, st["monthly"].get(m, 0.0), v, 0.011)
    assert len(st["monthly"]) == len(exp_monthly), "months=%s" % list(st["monthly"])


EXPECTED_DYN = {"trades": 81, "net": 1503.21, "pf": 3.756, "dd": 63.93}
EXPECTED_ORIG_G2 = {"n": 3, "net": 104.27}
EXPECTED = {"trades": 84, "tp": 60, "sl": 24, "net": 1607.48, "pf": 3.947,
            "dd": 63.93, "calmar": 25.14, "win_rate": 71.4,
            "is_pf": 3.642, "is_trades": 66, "oos_pf": 5.875, "oos_trades": 18,
            "monthly": {"2026-05": 136.47, "2026-06": 292.91, "2026-07": 152.74,
                        "2026-08": 376.75, "2026-09": 244.15, "2026-10": 135.58,
                        "2026-11": 268.88}}
EXPECTED_CAUSAL = {"trades": 92, "tp": 59, "sl": 33, "net": 1546.08, "pf": 3.646,
                   "dd": 65.13, "calmar": 23.74, "win_rate": 64.1,
                   "is_pf": 3.370, "is_trades": 74, "oos_pf": 5.510, "oos_trades": 18,
                   "monthly": {"2026-05": 136.47, "2026-06": 274.40, "2026-07": 150.97,
                               "2026-08": 375.22, "2026-09": 228.97, "2026-10": 133.21,
                               "2026-11": 246.84}}
OUT_CSV = "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-PRO-DYN-G2-standalone-trades-20261108.csv"
OUT_CSV_CAUSAL = "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-PRO-DYN-G2-causal-standalone-trades-20261108.csv"


def dyn_size_fn(r):
    return 1.5 if float(r["score"]) >= 80.0 else 1.0


def check_combined(st, tr, exp, tag):
    n_sl = sum(1 for t in tr if t["exit_reason"] == "SL")
    n_tp = sum(1 for t in tr if t["exit_reason"] == "TP")
    assert st["trades"] == exp["trades"], "%s trades=%d" % (tag, st["trades"])
    assert n_tp == exp["tp"] and n_sl == exp["sl"], "%s TP=%d SL=%d" % (tag, n_tp, n_sl)
    assert_close(tag + " net", st["net"], exp["net"], 0.011)
    assert_close(tag + " pf", st["pf"], exp["pf"], 0.001)
    assert_close(tag + " dd", st["max_dd"], exp["dd"], 0.011)
    assert_close(tag + " calmar", calmar_of(st), exp["calmar"], 0.01)
    assert_close(tag + " win_rate", st["win_rate"], exp["win_rate"], 0.05)
    assert_close(tag + " is_pf", st["is"]["pf"], exp["is_pf"], 0.001)
    assert st["is"]["trades"] == exp["is_trades"], "%s IS n=%d" % (tag, st["is"]["trades"])
    assert_close(tag + " oos_pf", st["oos"]["pf"], exp["oos_pf"], 0.001)
    assert st["oos"]["trades"] == exp["oos_trades"], "%s OOS n=%d" % (tag, st["oos"]["trades"])
    check_monthly(st, exp["monthly"])


def main():
    import argparse
    ap = argparse.ArgumentParser(description="PRO-DYN+G2 standalone backup")
    ap.add_argument("--causal-g2", action="store_true",
                    help="用因果版 G2（可复制）代替原版 G2（含未来函数）")
    args = ap.parse_args()
    print("=" * 76, flush=True)
    print("警告：原版G2含未来函数，仅用于复现曲线备份，不可直接实盘。", flush=True)
    print("  （出场后 30 根逆向筛选，决策点只知 1 根、筛选用了未来 29 根。）", flush=True)
    print("  --causal-g2 开关跑的是因果版 G2（当根超调<=0.18R + 次根反包确认），可复制。", flush=True)
    print("=" * 76, flush=True)
    atr_base, q1_sigs, feat = setup()
    tr_dyn, *_ = simulate_gated(bars, atr_base, q1_sigs, feat, gate_pro_dyn)
    st_dyn = run_stats("PRO-DYN", tr_dyn)
    st_dyn["_trades"] = tr_dyn
    print_stats("PRO-DYN base", st_dyn)
    assert st_dyn["trades"] == EXPECTED_DYN["trades"]
    assert_close("PRO-DYN net", st_dyn["net"], EXPECTED_DYN["net"], 0.011)
    assert_close("PRO-DYN pf", st_dyn["pf"], EXPECTED_DYN["pf"], 0.001)
    assert_close("PRO-DYN dd", st_dyn["max_dd"], EXPECTED_DYN["dd"], 0.011)
    if args.causal_g2:
        re_ = simulate_causal_g2(tr_dyn, size_fn=dyn_size_fn)
        out_csv, exp, tag = OUT_CSV_CAUSAL, EXPECTED_CAUSAL, "PRO-DYN+causal-G2"
        print("Causal-G2: n=%d net=%+.2f" % (len(re_), round(sum(t["net"] for t in re_), 2)), flush=True)
    else:
        re_ = simulate_reentry_orig(tr_dyn, size_fn=dyn_size_fn)
        re_net = round(sum(t["net"] for t in re_), 2)
        print("ORIG-G2: n=%d net=%+.2f（原版，含未来函数）" % (len(re_), re_net), flush=True)
        assert len(re_) == EXPECTED_ORIG_G2["n"], "ORIG-G2 n=%d" % len(re_)
        assert_close("ORIG-G2 net", re_net, EXPECTED_ORIG_G2["net"], 0.011)
        out_csv, exp, tag = OUT_CSV, EXPECTED, "PRO-DYN+G2"
    tr, ov = combine(tr_dyn, re_)
    assert ov == [], "overlaps: %s" % ov
    st = run_stats(tag, tr)
    st["_trades"] = tr
    print_stats(tag, st)
    check_combined(st, tr, exp, tag)
    write_trades_lots(tr, out_csv)
    print("明细已写：%s（size 列为真实手数 0.02/0.03）" % out_csv, flush=True)
    print("ALL ASSERTIONS PASSED: %s %+.2fU PF %.3f DD %.2fU %d 笔" % (
        tag, st["net"], st["pf"], st["max_dd"], st["trades"]), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
