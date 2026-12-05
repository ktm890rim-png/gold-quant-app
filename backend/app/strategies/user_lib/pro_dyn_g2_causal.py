"""PRO-DYN+G2 因果版（黄线），用户策略接入，执行兼容性 PARTIAL。

原版 G2 含未来函数，其 +1607.48U 仅作复现对照，禁止实盘；本模块只实现因果版

Source: user-strategies/originals/fixedpro-q1-ultra-20261108/
fixedpro-q1-PRO-DYN-G2-standalone-20261108.py (--causal-g2, delay=0).
Pure price helpers below are copied from that archive. Swings are confirmed
online after three right bars; future same-kind replacements cannot rewrite
past decisions. G2 is emitted as a fresh signal at its confirmation close,
never by moving a signal back to the mother's entry or inspecting future bars.
The app fills next open, uses a fixed lot and cannot enforce G2's 30-bar close
through this interface. See reports/port-pro-dyn-g2-causal.md for deviations.
No imports, execution or orders from mt5-trader. Observe only.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from ..base import BaseStrategy

MAX_RISK_ATRBASE = 3.8
MAX_BOX_WIDTH = 45.0
MIN_INIT_RISK = 1.0
DEFAULT_PARAMS = {}
PARAM_GRID = {}

# Original numerical rules, with a bounded end/array cache in the E1 helper.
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


def gen_elliott_abc(bars, atr, swings, end=None, prices=None):
    """E1：5 波推动 + ABC 调整结束点入场。"""
    n = len(bars) if end is None else end
    o, c = prices if prices is not None else (
        np.array([b["open"] for b in bars]),
        np.array([b["close"] for b in bars]))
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


def gate_pro_dyn(feat, i, sig, entry, **kw):
    if not _pro_pass(feat, i, sig, entry, **kw):
        return (0.0, "")
    sc = _pro_score(sig)
    return (1.5, sc) if sc >= 80.0 else (1.0, sc)


def _causal_entries(bars, atr_values):
    """E1/Q1 candidates using only swings visible at each decision close.

    A same-kind replacement affects only subsequent decisions. Unlike the
    archive's full-history swing compression, this never backfills a signal.
    """
    hi = np.array([b['high'] for b in bars])
    lo = np.array([b['low'] for b in bars])
    prices = (np.array([b['open'] for b in bars]),
              np.array([b['close'] for b in bars]))
    swings = []
    for i in range(len(bars)):
        if i >= 6:
            k = i - 3
            hw, lw = hi[k - 3:i + 1], lo[k - 3:i + 1]
            swing = None
            if hi[k] == hw.max() and (hw == hi[k]).sum() == 1:
                swing = dict(idx=k, price=hi[k], kind='H', confirm=i)
            elif lo[k] == lw.min() and (lw == lo[k]).sum() == 1:
                swing = dict(idx=k, price=lo[k], kind='L', confirm=i)
            if swing is not None:
                if swings and swings[-1]['kind'] == swing['kind']:
                    if ((swing['kind'] == 'H' and swing['price'] > swings[-1]['price'])
                            or (swing['kind'] == 'L' and swing['price'] < swings[-1]['price'])):
                        swings[-1] = swing
                else:
                    swings.append(swing)
        # Only windows whose ninth swing confirmed within the last 24 bars
        # can still trigger. Keep eight preceding swings for the pattern.
        first = len(swings)
        while first > 0 and swings[first - 1]['confirm'] >= i - 24:
            first -= 1
        recent = swings[max(0, first - 8):]
        candidates = gen_elliott_abc(bars, atr_values, recent,
                                     end=i + 1, prices=prices)
        current = [s for s in candidates if s['idx'] == i]
        yield i, transform_signals(current, bars, atr_values, 0.0, 1.5)


def _er20(bars):
    """Exact ER20 arithmetic from build_features; other features are unused."""
    cl = np.array([b['close'] for b in bars], dtype=float)
    out = np.full(len(bars), np.nan)
    delta = np.abs(np.diff(cl, prepend=cl[0]))
    cs = np.concatenate([[0.0], np.cumsum(delta)])
    for i in range(20, len(bars)):
        den = cs[i + 1] - cs[i + 1 - 20]
        if den > 0:
            out[i] = abs(cl[i] - cl[i - 20]) / den
    return out


def _revival_confirmation(parent, stop_bar, next_bar=None):
    """Return 'now', 'next' or None; only the stop/confirmation bars are read."""
    risk = abs(parent['entry'] - parent['stop'])
    if parent['score'] < 80.0 or risk < 4.0:
        return None
    d, stop = parent['dir'], parent['stop']
    overshoot = ((stop - stop_bar['low']) if d == 1
                 else (stop_bar['high'] - stop)) / risk
    if overshoot > 0.18:
        return None
    if d * (stop_bar['close'] - stop) > 0:
        return 'now'
    if next_bar is None:
        return 'next'
    mid = (stop_bar['open'] + stop_bar['close']) / 2.0
    if d * (next_bar['close'] - stop) > 0 and d * (next_bar['close'] - mid) > 0:
        return 'now'
    return None


class ProDynG2CausalStrategy(BaseStrategy):
    name = 'PRO-DYN+G2 因果版（黄线）'
    description = ('PRO-DYN + 因果 G2；PARTIAL：确认收盘发信号、App 次根开盘成交，'
                   '动态手数及30根限时退出未获引擎支持；仅观察。')
    default_params = DEFAULT_PARAMS
    param_grid = PARAM_GRID
    lifecycle = 'observe'
    enabled = False

    def generate_signals(self, df):
        if df is None:
            df = pd.DataFrame(columns=['time', 'open', 'high', 'low', 'close', 'volume'])
        out = self.empty_signals(df)
        # Extra columns are audit metadata, not engine execution overrides.
        out['signal_kind'] = ''
        out['score'] = np.nan
        out['requested_lot'] = np.nan
        out['reference_entry_close'] = np.nan
        out['mother_stop_bar'] = np.nan
        out['expiry_bar'] = np.nan
        if len(df) == 0:
            return self.finalize_signals(out)
        times = df['time'] if 'time' in df else df.index
        if pd.api.types.is_numeric_dtype(times):
            ts = pd.to_datetime(times, unit='s', utc=True)
        else:
            ts = pd.to_datetime(times, utc=True)
        bars = df[['open', 'high', 'low', 'close']].astype(float).to_dict('records')
        for b, t in zip(bars, ts):
            b['time'] = int(t.timestamp())
        atr_values = np.array(atr_arr(bars, 14), dtype=float)
        atr_base = _sma_finite(list(atr_values), 40)
        feat = {'er20': _er20(bars)}
        mother = None
        waiting = None

        def emit(i, parent, kind, stop_idx=None):
            # One signal slot per bar; a mother candidate takes precedence.
            if out.iloc[i]['signal'] != 0:
                return
            values = dict(signal=parent['dir'], sl_price=parent['stop'],
                          tp_price=parent['tp'], signal_kind=kind,
                          score=parent['score'],
                          requested_lot=0.03 if parent['score'] >= 80 else 0.02,
                          reference_entry_close=bars[i]['close'])
            if stop_idx is not None:
                values.update(mother_stop_bar=stop_idx, expiry_bar=stop_idx + 30)
            for key, value in values.items():
                out.iat[i, out.columns.get_loc(key)] = value

        for i, candidates in _causal_entries(bars, atr_values):
            exited = False
            revival = None
            if waiting is not None:
                parent, eb, stop_idx = waiting
                if _revival_confirmation(parent, eb, bars[i]) == 'now':
                    revival = (parent, stop_idx)
                waiting = None  # exactly the next bar, never a later search
            # The archive runs mother trades separately from G2 trades.
            # Reconstruct its close-fill mother ledger causally, not an app
            # fill ledger (generate_signals has no execution feedback).
            if mother is not None and i > mother['entry_idx']:
                d = mother['dir']
                stopped = (bars[i]['low'] <= mother['stop'] if d == 1
                           else bars[i]['high'] >= mother['stop'])
                target = (bars[i]['high'] >= mother['tp'] if d == 1
                          else bars[i]['low'] <= mother['tp'])
                if stopped or target:
                    if stopped:
                        confirmation = _revival_confirmation(mother, bars[i])
                        if confirmation == 'now':
                            revival = (mother, i)
                        elif confirmation == 'next':
                            waiting = (mother, bars[i], i)
                    mother = None
                    exited = True
            if mother is None and not exited and candidates:
                # Source simulator chooses first candidate before gating.
                sig = candidates[0]
                entry = bars[i]['close']
                size, score = gate_pro_dyn(feat, i, sig, entry)
                risk = abs(entry - sig['stop'])
                if (size and risk > 0 and math.isfinite(atr_base[i])
                        and risk <= MAX_RISK_ATRBASE * atr_base[i]):
                    mother = dict(sig, entry=entry, entry_idx=i, score=score)
                    emit(i, mother, 'pro_dyn')
            if revival is not None:
                emit(i, revival[0], 'g2_causal', revival[1])
        return self.finalize_signals(out)


STRATEGY_CLASS = ProDynG2CausalStrategy
