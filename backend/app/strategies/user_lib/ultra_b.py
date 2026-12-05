"""ULTRA-B 红线: standalone decision port through the user intake contract.

Source: user-strategies/originals/fixedpro-q1-ultra-20261108/
fixedpro-q1-ULTRA-B-standalone-20261108.py. Helpers below are copied verbatim.
PARTIAL execution parity; see reports/port-ultra-b.md. No file/network/order I/O.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd

try:
    from ..base import BaseStrategy
except ImportError:
    from backend.app.strategies.base import BaseStrategy

USD_PT_FULL = 2.0
COST_FULL = 0.36
MAX_RISK_ATRBASE = 3.8
MAX_BOX_WIDTH = 45.0
MIN_INIT_RISK = 1.0
DEFAULT_PARAMS = {}
PARAM_GRID = {}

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


def _tgate_block(timestamp, score):
    dt = datetime.fromtimestamp(timestamp, timezone.utc)
    return (dt.hour == 12 and dt.minute <= 25) or (dt.hour == 19 and score < 95)


def _gate(candles, feat, i, sig, entry):
    if not _pro_pass(feat, i, sig, entry):
        return 0.0, ""
    score = _pro_score(sig)
    if _tgate_block(candles[i]["time"], score):
        return 0.0, ""
    return (1.5 if score >= 80 and _risk(entry, sig) <= 12.5 else 1.0), score


def _g2_confirmation(candles, parent, exit_idx):
    """Only the stop bar and, if necessary, its next closed bar are consulted.

    No forward-window adverse-price filter; no G2-on-G2 recursion. The source
    applies T-Gate only to base trades, and sizes G2 using the MOTHER's risk.
    """
    risk = abs(parent["entry_price"] - parent["stop_init"])
    if parent["exit_reason"] != "SL" or float(parent["score"]) < 80 or risk < 4:
        return None
    direction = 1 if parent["direction"] == "long" else -1
    stop = parent["stop_init"]
    bar = candles[exit_idx]
    overshoot = ((stop - bar["low"]) if direction == 1 else (bar["high"] - stop)) / risk
    if overshoot > 0.18:
        return None
    if direction * (bar["close"] - stop) > 0:
        return exit_idx
    if exit_idx + 1 < len(candles):
        close = candles[exit_idx + 1]["close"]
        mid = (bar["open"] + bar["close"]) / 2.0
        if direction * (close - stop) > 0 and direction * (close - mid) > 0:
            return exit_idx + 1
    return None


class UltraBStrategy(BaseStrategy):
    name = "ULTRA-B 红线"
    description = "ULTRA-B 原版决策移植（PARTIAL）：PRO-DYN + 因果 G2 + T-Gate；手数见 intended_lot。"
    default_params = DEFAULT_PARAMS
    param_grid = PARAM_GRID
    lifecycle = "observe"
    enabled = False

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        out = self.empty_signals(df)
        for col in ("score", "intended_lot", "reference_entry", "mother_risk", "g2_deadline_bar"):
            out[col] = np.nan
        out["signal_kind"] = ""
        # Original feature builder indexes 27; no valid ABC setup is possible
        # before this warmup. Guard also covers sliding_window_view (<7 bars).
        if len(df) < 28:
            return self.finalize_signals(out)
        times = df["time"]
        if pd.api.types.is_numeric_dtype(times):
            stamps = pd.to_datetime(times, unit="s", utc=True)
        else:
            stamps = pd.to_datetime(times, utc=True)
        if stamps.isna().any():
            raise ValueError("ULTRA-B requires valid UTC bar timestamps")
        candles = df[["open", "high", "low", "close"]].astype(float).to_dict("records")
        for bar, ts in zip(candles, stamps):
            bar["time"] = int(ts.timestamp())
        atr_values = np.array(atr_arr(candles, 14), dtype=float)
        atr_base = np.array(_sma_finite(list(atr_values), 40), dtype=float)
        swings = find_swings(np.array([b["high"] for b in candles]),
                             np.array([b["low"] for b in candles]))
        base = gen_elliott_abc(candles, atr_values, swings)
        for sig in base:
            sig["mode"] = "E1_elliott_abc"
        q1 = transform_signals(base, candles, atr_values, 0.0, 1.5)
        features = build_features(candles)
        # Source-close shadow book preserves which base mothers are eligible.
        # It is NOT the app's execution book (the contract offers no fill hook).
        mothers, *_ = simulate_gated(
            candles, atr_base, q1, features,
            lambda feat, i, sig, entry: _gate(candles, feat, i, sig, entry))
        index_of = {b["time"]: i for i, b in enumerate(candles)}

        def emit(parent, i, kind, deadline=np.nan):
            if out.iloc[i]["signal"] != 0:
                # A frame has only one signal slot: source base takes priority.
                return
            risk = abs(parent["entry_price"] - parent["stop_init"])
            values = {
                "signal": 1 if parent["direction"] == "long" else -1,
                "sl_price": parent["stop_init"], "tp_price": parent["tp_price"],
                "score": float(parent["score"]),
                "intended_lot": 0.03 if float(parent["score"]) >= 80 and risk <= 12.5 else 0.02,
                "reference_entry": candles[i]["close"], "mother_risk": risk,
                "signal_kind": kind, "g2_deadline_bar": deadline,
            }
            for key, value in values.items():
                out.iat[i, out.columns.get_loc(key)] = value

        for parent in mothers:
            emit(parent, index_of[parent["entry_time"]], "base")
        for parent in mothers:
            ei = index_of[parent["exit_time"]]
            confirmation = _g2_confirmation(candles, parent, ei)
            if confirmation is not None:
                deadline = ei + 30
                emit(parent, confirmation, "g2", deadline)
        return self.finalize_signals(out)


STRATEGY_CLASS = UltraBStrategy
