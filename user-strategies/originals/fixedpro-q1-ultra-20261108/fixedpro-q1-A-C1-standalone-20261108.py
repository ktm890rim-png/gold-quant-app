#!/usr/bin/env python3
"""Q1 弱月 A-C1 单独备份 2026-11-08。

变体定义：E1 Elliott ABC 入场 + SL=C 极值 0.0ATR + TP 1.5R（即 Q1），
入场前加一道门控：ER20 >= 0.35 跳过信号（入场前 100 分钟已高效位移，
E1 最怕追动能末端；ER20>=0.35 的 15 笔 Q1 原信号只赢 1 笔、净 -160.71U）。

回测结果（干净数据 data/XAUUSD_M5_fresh_20261108.csv，32,964 根 5m，
2026-05-24 22:00 ~ 2026-11-06 21:55 UTC，0.02 手、成本 0.36U/笔）：
  全窗口 +762.46U、PF 1.677、回撤 127.10U、150 笔、胜率 53.3%、分月 7/7
  7 月 +38.17U（18 笔）、10 月 +52.14U（26 笔）、弱月合计 +90.31U
  样本内 05-24~10-05：122 笔 +544.78U PF 1.556
  样本外 10-06~11-06：28 笔 +217.68U PF 2.485
  邻阈 0.30/0.35/0.40 三档全成立；Q1 基线 +601.75U/PF 1.461/回撤 136.26U/165 笔
  地位：五路 57 组中总协调员首选推荐——单条件、样本量足、证据链最稳；
  盈利最高是 A-C2（+815.63U），但 A-C2 阈值全窗口挑的、过拟合风险最高。

来源：本文件为单文件独立备份，代码一字照抄原脚本链——
  E1 引擎（find_swings / gen_elliott_abc）← research/fixedpro_classic_20261108.py
  Q1 派生（transform_signals，SL 0.0ATR / TP 1.5R）← research/fixedpro_e1_drawdown_polish_20261108.py
  门控 + 模拟器 + 指标（build_features / gate / simulate_gated）← research/fixedpro_q1_weakmonth_chop_20261108.py
  统计（stats / monthly / segment / run_stats / fmt_ts）← research/fixedpro_chop_mode_20261108.py
  ATR / RMA / load_bars / _sma_finite ← strategies/pine_py/indicators.py、multi_regime_smc_ignition.py
除 numpy 与标准库外零依赖；不读其他 research 脚本、不动模拟盘、不碰 state.json。
运行：python3 fixedpro-q1-A-C1-standalone-20261108.py
输出：fixedpro-q1weak-A-C1-standalone-trades-20261108.csv（明细）、
      fixedpro-q1-A-C1-standalone-summary-20261108.json（汇总）
运行结束自带断言：Q1 基线对照须一字不差（+601.75U/PF 1.461/DD 136.26U/165 笔），
本变体须与 +762.46U/PF 1.677/DD 127.10U/150 笔一字不差，否则报错退出。
"""
from __future__ import annotations

import csv
import json
import math
import os
import sys
from datetime import datetime, timezone

import numpy as np

DATA = "/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261108.csv"
OUT = "/home/hatch/workspace/mt5-trader/research"
TAG = "A-C1_ER20_SKIP35"
TRADES_CSV = f"{OUT}/fixedpro-q1weak-A-C1-standalone-trades-20261108.csv"
SUMMARY_JSON = f"{OUT}/fixedpro-q1-A-C1-standalone-summary-20261108.json"

USD_PT_FULL = 2.0
COST_FULL = 0.36
MAX_RISK_ATRBASE = 3.8
IS_END = datetime(2026, 10, 6, tzinfo=timezone.utc).timestamp()

Q1_NET, Q1_PF, Q1_DD, Q1_N = 601.75, 1.461, 136.26, 165
Q1_JUL, Q1_OCT = 13.27, 6.44
EXPECTED = {"net": 762.46, "pf": 1.677, "max_dd": 127.10, "trades": 150,
            "jul_net": 38.17, "oct_net": 52.14}


# ---------------- 基础工具 ----------------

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


# ---------------- E1 引擎 ----------------

def rolling_min_max(a, n):
    """每根 i 返回 a[i-n:i]（不含 i）的滚动 min/max；不足 n 根为 nan。"""
    out_lo = np.full(len(a), np.nan)
    out_hi = np.full(len(a), np.nan)
    if len(a) > n:
        w = np.lib.stride_tricks.sliding_window_view(a, n)
        out_lo[n:] = w[:-1].min(axis=1)
        out_hi[n:] = w[:-1].max(axis=1)
    return out_lo, out_hi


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


# ---------------- 指标（全部因果：只用 i 及之前） ----------------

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


# ---------------- 门控：A-C1 ----------------

def gate(feat, i, direction):
    """A-C1：ER20>=0.35 跳过信号；NaN（暖机期）一律放行。"""
    v = feat["er20"][i]
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return 1.0
    return 0.0 if v >= 0.35 else 1.0


# ---------------- 模拟器 ----------------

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
                    "mode": pos["mode"], "track": pos["track"], "score": "",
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
            size = gate_fn(feat, i, s["dir"])
            if size == 0.0:
                gated_skip += 1
                continue
            entry = bars[i]["close"]
            risk = abs(entry - s["stop"])
            ab = atr_base[i]
            if not (risk > 0 and math.isfinite(ab) and risk <= MAX_RISK_ATRBASE * ab):
                blocked_risk += 1
                continue
            if size == 0.5:
                half_trades += 1
            pos = {"dir": s["dir"], "entry_idx": i, "entry": entry,
                   "stop": s["stop"], "tp": s["tp"], "mode": s["mode"],
                   "track": s["track"], "width": s["width"], "size": size}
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
            "mode": pos["mode"], "track": pos["track"], "score": "",
            "box_width": round(pos["width"], 2),
            "entry_price": entry, "stop_init": pos["stop"],
            "tp1_price": "", "tp_price": pos["tp"], "tp1_hit": False,
            "exit_price": ex, "exit_reason": "END",
            "bars_held": i - pos["entry_idx"],
            "gross": round(gross, 2), "net": round(gross - cost, 2),
            "size": pos["size"],
        })
    return trades, blocked_pos, blocked_risk, gated_skip, half_trades


def month_dd(trades, month):
    """某月内（按出场时间）从 0 起的累计净值峰值-谷底回撤。"""
    eq = 0.0
    peak = 0.0
    dd = 0.0
    for t in trades:
        if fmt_ts(t["exit_time"])[:7] != month:
            continue
        eq += t["net"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return round(dd, 2)


def write_trades_csv(trades, path):
    fields = ["entry_time", "exit_time", "direction", "mode", "track",
              "score", "box_width", "entry_price", "stop_init", "tp1_price",
              "tp_price", "tp1_hit", "exit_price", "exit_reason",
              "bars_held", "gross", "net", "size"]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for t in trades:
            row = dict(t)
            row["entry_time"] = fmt_ts(t["entry_time"])
            row["exit_time"] = fmt_ts(t["exit_time"])
            w.writerow({k: row.get(k, "") for k in fields})


# ---------------- 统计 ----------------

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


def main():
    bars = load_bars(DATA)
    print(f"bars: {len(bars)}, {fmt_ts(bars[0]['time'])} ~ "
          f"{fmt_ts(bars[-1]['time'])}", flush=True)
    by_day = {}
    for b in bars:
        by_day.setdefault(fmt_ts(b["time"])[:10], 0)
        by_day[fmt_ts(b["time"])[:10]] += 1
    assert by_day.get("2026-09-06", 0) == 24, "09-06 周日夜盘缺档！"
    assert by_day.get("2026-09-07", 0) > 200, "09-07 缺档！"
    o1006 = [b for b in bars if fmt_ts(b["time"]) == "2026-10-06 00:00"]
    assert o1006 and abs(o1006[0]["open"] - 4134.16) < 5, "10-06 开盘价对不上！"
    print("  数据校验通过", flush=True)

    atr = np.array(atr_arr(bars, 14), dtype=float)
    atr_base = np.array(_sma_finite(list(atr), 40), dtype=float)
    h = np.array([b["high"] for b in bars])
    lo = np.array([b["low"] for b in bars])
    swings = find_swings(h, lo)
    base_sigs = gen_elliott_abc(bars, atr, swings)
    for s in base_sigs:
        s["mode"] = "E1_elliott_abc"
    print(f"  摆动点：{len(swings)} 个，E1 信号：{len(base_sigs)} 笔", flush=True)
    assert len(base_sigs) == 187, f"E1 信号数变了：{len(base_sigs)}（应为 187）"
    q1_sigs = transform_signals(base_sigs, bars, atr, 0.0, 1.5)
    print(f"  Q1 信号（SL 0.0ATR / TP 1.5R）：{len(q1_sigs)} 笔", flush=True)

    feat = build_features(bars)
    print("  指标就绪：CHOP14/CHOP72/ER20/ER72/ER288/ADX14/EMA72（全因果）", flush=True)

    # Q1 基线对照（无门控）：必须一字不差，证明本文件引擎与原脚本链一致
    tr0, _, _, _, _ = simulate_gated(bars, atr_base, q1_sigs, feat,
                                     lambda f, i, d: 1.0)
    b0 = run_stats("Q1_BASELINE", tr0)
    assert abs(b0["net"] - Q1_NET) < 0.01 and abs(b0["pf"] - Q1_PF) < 0.001 \
        and abs(b0["max_dd"] - Q1_DD) < 0.01 and b0["trades"] == Q1_N, \
        f"Q1 基线复现失败：{b0}"
    print(f"  Q1 基线对照通过：+{b0['net']}U PF {b0['pf']} DD {b0['max_dd']}U "
          f"{b0['trades']} 笔", flush=True)

    tr, blk_pos, blk_risk, gated_skip, half_n = simulate_gated(
        bars, atr_base, q1_sigs, feat, gate)
    st = run_stats(TAG, tr)
    st["description"] = "跳过：ER20>=0.35（入场前 100 分钟已高效位移）"
    st["signals"] = len(q1_sigs)
    st["blocked_by_position"] = blk_pos
    st["blocked_by_risk"] = blk_risk
    st["gated_skip"] = gated_skip
    st["half_size_trades"] = half_n
    st["jul_net"] = st["monthly"].get("2026-07", 0.0)
    st["oct_net"] = st["monthly"].get("2026-10", 0.0)
    st["jul_trades"] = sum(1 for t in tr if fmt_ts(t["exit_time"])[:7] == "2026-07")
    st["oct_trades"] = sum(1 for t in tr if fmt_ts(t["exit_time"])[:7] == "2026-10")
    st["jul_oct_sum"] = round(st["jul_net"] + st["oct_net"], 2)
    st["jul_dd"] = month_dd(tr, "2026-07")
    st["oct_dd"] = month_dd(tr, "2026-10")
    st["jul_win_rate"] = round(100 * sum(
        1 for t in tr if fmt_ts(t["exit_time"])[:7] == "2026-07" and t["net"] > 0)
        / max(st["jul_trades"], 1), 1)
    st["oct_win_rate"] = round(100 * sum(
        1 for t in tr if fmt_ts(t["exit_time"])[:7] == "2026-10" and t["net"] > 0)
        / max(st["oct_trades"], 1), 1)
    st["round_pass"] = bool(
        st["pass"]["overall"]
        and st["jul_oct_sum"] > Q1_JUL + Q1_OCT
        and st["jul_net"] >= Q1_JUL and st["oct_net"] >= Q1_OCT
        and st["net"] >= Q1_NET)
    write_trades_csv(tr, TRADES_CSV)
    with open(SUMMARY_JSON, "w") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    print(f"\n### {TAG} ... gated_skip={gated_skip} half={half_n} "
          f"blocked_pos={blk_pos} blocked_risk={blk_risk}", flush=True)
    print(f"  net {st['net']}U PF {st['pf']} DD {st['max_dd']}U "
          f"n={st['trades']} win {st['win_rate']}% | "
          f"IS {st['is']['net']}/{st['is']['pf']} (n={st['is']['trades']}) | "
          f"OOS {st['oos']['net']}/{st['oos']['pf']} (n={st['oos']['trades']}) | "
          f"分月 {st['pass']['positive_months']} | 四项 {st['pass']['overall']}", flush=True)
    print(f"  7月 {st['jul_net']}U (n={st['jul_trades']}, 胜 {st['jul_win_rate']}%, "
          f"月内DD {st['jul_dd']}U) | 10月 {st['oct_net']}U "
          f"(n={st['oct_trades']}, 胜 {st['oct_win_rate']}%, 月内DD {st['oct_dd']}U) | "
          f"7+10={st['jul_oct_sum']}U | 本轮口径 {'成立' if st['round_pass'] else '不成立'}",
          flush=True)
    print(f"明细已写：{TRADES_CSV}", flush=True)
    print(f"汇总已写：{SUMMARY_JSON}", flush=True)

    assert abs(st["net"] - EXPECTED["net"]) < 0.01 \
        and abs(st["pf"] - EXPECTED["pf"]) < 0.001 \
        and abs(st["max_dd"] - EXPECTED["max_dd"]) < 0.01 \
        and st["trades"] == EXPECTED["trades"] \
        and abs(st["jul_net"] - EXPECTED["jul_net"]) < 0.01 \
        and abs(st["oct_net"] - EXPECTED["oct_net"]) < 0.01, \
        f"A-C1 复现失败：{st}"
    print(f"\nA-C1 复现通过：与 +{EXPECTED['net']}U/PF {EXPECTED['pf']}/"
          f"DD {EXPECTED['max_dd']}U/{EXPECTED['trades']} 笔一字不差", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
