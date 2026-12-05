"""BBAWE Fusion — faithful port of the owner's existing "maxbb" strategy.

Source (read-only reference, NOT imported):
    ~/workspace/mt5-trader/strategies/pine_py/maxbb_fusion_v21.py
    (registered as "maxbb", weight 1.0, in the old fusion committee at
    ~/workspace/mt5-trader/strategies/fusion.py)
    Itself transcribed from the owner's Pine v5 indicator
    pine/js/maxbb_fusion_v21.js, titled "MA Cross x BBAWE 融合指标 v21".

!!! WHAT "BBAWE" IS IN THE OLD CODE — READ THIS !!!
    The string "BBAWE" appears NOWHERE in the old repo except inside
    that one indicator title. It is never expanded, never defined, and
    there is no standalone BBAWE module; jinshao.py contains no BB/AO
    logic at all. What maxbb_fusion_v21.evaluate() ACTUALLY implements,
    and what this port therefore implements, is:

      * MA-Cross trend layer: short MA (default EMA 50) vs long MA
        (default EMA 100, type selectable SMA/EMA/WMA/LinReg) plus the
        long-MA slope over slopeLen bars -> up / down regime segments.
      * Bollinger layer: BB(bbLen=20, bbMult=2.0), SMA basis, population
        stdev (the old stdev_arr divides by n, Pine ta.stdev biased).
      * Awesome Oscillator: AO = SMA(hl2, aoFastLen=5) - SMA(hl2,
        aoSlowLen=34) (classic Bill Williams AO on the median price).
      * "Mid-band breakout" entries: EMA(close, fastLen=3) crosses the
        BB basis, filtered by AO rising/falling (useAO), close still
        inside the bands (useBBIn), squeeze off (useSqz; squeeze = BB
        width <= sqzPct% of its own sqzLen SMA), and trend direction
        (useTrd).
      * Dip / rip piercing trackers: price pierces the lower / upper
        band (or a pullback watch), depth tracked in ATR units, body-
        break bars, wait-bars, cooldown, re-arm rules, and a star
        quality rating (2-star = deep + wick/recovery confirmed or a
        body-break; 1-star otherwise, gated by showOneStar).
      * Vetoes: vetoRip (default True) blocks rip shorts while the MA
        layer is bullish unless body-qualified; vetoDip (default False)
        is the mirror for dip longs.

    CLOSEST DOCUMENTED READING (flagged, not fact): "BBAWE" most
    plausibly names the Bollinger + Awesome-Oscillator wave/piercing
    engine of that Pine indicator, fused with an MA Cross trend layer
    ("MA Cross x BBAWE"). The owner can correct this reading; the CODE
    below does not depend on the name — it follows the old file's logic
    line by line.

PORT / ADAPTATION NOTES (flagged, not silent):
    1. The old evaluate(bars) returned ONLY the last bar's committee
       verdict {direction, strength, tag}, including 0.2-strength
       "regime weak votes" on bars with no event. This app's contract
       needs a signal per bar, so this port emits a signal ONLY on the
       old code's EVENT bars (breakout / dip / rip). The 0.2 regime
       weak votes are deliberately NOT turned into signals — they were
       committee votes, not trade entries. If both a buy and a sell
       event land on the same bar, the old verdict priority is applied:
       dip/rip 2-star > breakout > dip/rip 1-star (ties keep the old
       append order: breakout, then dip, then rip).
    2. The old strategy emitted NO SL/TP (the committee / risk layer
       owned exits). This app's contract requires a hard SL on every
       signal, so SL/TP are added from the signal bar's ATR(14):
       SL = close -/+ sl_atr_mult * ATR, TP = close +/- tp_atr_mult *
       ATR, defaults 1.5 / 3.0. THESE ARE NEW-APP ADDITIONS, not values
       from the old file.
    3. ATR in the old code is Pine ta.atr: Wilder RMA seeded with an
       SMA, and the indicator helpers use Pine NaN semantics. Those
       helpers are re-implemented list-based below with the SAME
       semantics (NOT pandas / base.atr, whose ewm seeding differs),
       so warm-up behaviour matches the old file bar for bar.
    4. The old evaluate() refused to run with < 130 bars
       ("maxbb-data-short"). The state machine still PROCESSES early
       bars (its dip/rip state evolves from bar 1, and Pine-style EMA
       seeding makes the series finite long before bar 130), but this
       port emits NO signal on bars 0..128 — the per-bar equivalent of
       the old "not enough history" refusal. Bars whose indicators are
       not yet finite are skipped by the state machine exactly as the
       old loop skipped them (continue).
    5. Parameter names and defaults are copied VERBATIM from the old
       DEFAULTS dict (camelCase kept on purpose). The only added keys
       are sl_atr_mult / tp_atr_mult (note 2).

This module only computes signals. It never places orders and never
imports anything from ~/workspace/mt5-trader.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

try:  # package import (normal use inside backend/app)
    from .base import BaseStrategy
except ImportError:  # pragma: no cover - direct file loading in tests
    from base import BaseStrategy  # type: ignore

__all__ = ["BbaweFusionStrategy", "MaxbbFusionStrategy",
           "DEFAULT_PARAMS", "PARAM_GRID", "compute_events"]


# ---------------------------------------------------------------------------
# Indicator helpers — list-based, Pine semantics, transcribed from the old
# ~/workspace/mt5-trader/strategies/pine_py/indicators.py (read-only source).
# ---------------------------------------------------------------------------

def _is_finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(v)


def _sma_arr(src: List[float], n: int) -> List[float]:
    out = [math.nan] * len(src)
    s = 0.0
    for i, v in enumerate(src):
        if not _is_finite(v):
            continue
        s += v
        if i >= n:
            s -= src[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def _ema_arr(src: List[float], n: int) -> List[float]:
    out = [math.nan] * len(src)
    k = 2.0 / (n + 1)
    e = math.nan
    for i, v in enumerate(src):
        if not _is_finite(v):
            continue
        e = v if math.isnan(e) else v * k + e * (1 - k)
        out[i] = e
    return out


def _wma_arr(src: List[float], n: int) -> List[float]:
    out = [math.nan] * len(src)
    denom = n * (n + 1) / 2
    for i in range(n - 1, len(src)):
        s = 0.0
        ok = True
        for j in range(n):
            v = src[i - j]
            if not _is_finite(v):
                ok = False
                break
            s += v * (n - j)
        if ok:
            out[i] = s / denom
    return out


def _linreg_arr(src: List[float], n: int) -> List[float]:
    out = [math.nan] * len(src)
    sx = n * (n - 1) / 2
    sxx = (n - 1) * n * (2 * n - 1) / 6
    denom = n * sxx - sx * sx
    for i in range(n - 1, len(src)):
        sy = 0.0
        sxy = 0.0
        ok = True
        for j in range(n):
            v = src[i - n + 1 + j]
            if not _is_finite(v):
                ok = False
                break
            sy += v
            sxy += v * j
        if not ok or denom == 0:
            continue
        slope = (n * sxy - sx * sy) / denom
        intercept = (sy - slope * sx) / n
        out[i] = intercept + slope * (n - 1)
    return out


def _stdev_arr(src: List[float], n: int) -> List[float]:
    out = [math.nan] * len(src)
    ma = _sma_arr(src, n)
    for i in range(n - 1, len(src)):
        if not _is_finite(ma[i]):
            continue
        s = 0.0
        ok = True
        for j in range(n):
            v = src[i - j]
            if not _is_finite(v):
                ok = False
                break
            s += (v - ma[i]) ** 2
        if ok:
            out[i] = math.sqrt(s / n)
    return out


def _rma_arr(src: List[float], n: int) -> List[float]:
    """Wilder RMA: first n-1 NaN, bar n seeded with SMA(n), then Wilder."""
    out = [math.nan] * len(src)
    r = math.nan
    for i, v in enumerate(src):
        if not _is_finite(v):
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


def _atr_arr(opens: List[float], highs: List[float], lows: List[float],
             closes: List[float], n: int) -> List[float]:
    # Old atr_arr took candle dicts; only high/low/close are used.
    _ = opens
    tr = []
    for i in range(len(closes)):
        if i == 0:
            tr.append(highs[i] - lows[i])
        else:
            pc = closes[i - 1]
            tr.append(max(highs[i] - lows[i],
                          abs(highs[i] - pc), abs(lows[i] - pc)))
    return _rma_arr(tr, n)


def _crossover(a: List[float], b: List[float], i: int) -> bool:
    return (i > 0 and _is_finite(a[i - 1]) and _is_finite(b[i - 1])
            and a[i - 1] <= b[i - 1] and a[i] > b[i])


def _crossunder(a: List[float], b: List[float], i: int) -> bool:
    return (i > 0 and _is_finite(a[i - 1]) and _is_finite(b[i - 1])
            and a[i - 1] >= b[i - 1] and a[i] < b[i])


def _ma_by_type(src: List[float], length: int, ma_type: str) -> List[float]:
    if ma_type == "SMA":
        return _sma_arr(src, length)
    if ma_type == "WMA":
        return _wma_arr(src, length)
    if ma_type == "LinReg":
        return _linreg_arr(src, length)
    return _ema_arr(src, length)


# ---------------------------------------------------------------------------
# Parameters — copied VERBATIM from the old DEFAULTS dict in
# maxbb_fusion_v21.py, plus the flagged new-app SL/TP additions.
# ---------------------------------------------------------------------------

DEFAULT_PARAMS: dict = {
    "shortLen": 50, "longLen": 100, "maType": "EMA", "slopeLen": 5,
    "bbLen": 20, "bbMult": 2.0, "fastLen": 3, "aoFastLen": 5, "aoSlowLen": 34,
    "sqzLen": 100, "sqzPct": 50,
    "waitBars": 2, "tolATR": 0.02, "bigWickATR": 0.8, "minDepthATR": 0.03,
    "counterMul": 1.5, "coolBars": 10, "starDepthATR": 0.4, "starWickRatio": 1.0,
    "starRecovPct": 20, "widePct": 150, "wideDepthMul": 2.0,
    "usePullback": True, "vetoRip": True, "vetoDip": False,
    "bodyBreakOn": True, "bodyRearm": True, "showOneStar": True,
    "useAO": True, "useBBIn": True, "useSqz": True, "useTrd": True,
    "mintick": 0.01,
    # --- new-app additions (NOT in the old file) -------------------------
    "sl_atr_mult": 1.5,
    "tp_atr_mult": 3.0,
}

# New-app mining grid (the old file had no parameter grid).
PARAM_GRID: dict = {
    "bbMult": [1.8, 2.0, 2.5],
    "counterMul": [1.0, 1.5, 2.0],
    "minDepthATR": [0.03, 0.05, 0.1],
    "sl_atr_mult": [1.0, 1.5, 2.0],
    "tp_atr_mult": [2.0, 3.0, 4.0],
}


# ---------------------------------------------------------------------------
# Event engine — the old evaluate() bar loop, transcribed line by line.
# Instead of returning only the last bar's verdict, it records the chosen
# event for EVERY bar: {bar_index: (side, kind, stars)} with side in
# {"buy", "sell"}, kind in {"breakout", "dip", "rip"}.
# ---------------------------------------------------------------------------

def _event_rank(event: Tuple[int, str, str, int]) -> int:
    # Old verdict priority: dip/rip 2-star > breakout > dip/rip 1-star.
    _i, _side, kind, stars = event
    if kind in ("dip", "rip") and stars == 2:
        return 0
    if kind == "breakout":
        return 1
    return 2


def compute_events(df: pd.DataFrame, params: Optional[dict] = None
                   ) -> Tuple[Dict[int, Tuple[str, str, int]], List[float]]:
    """Run the old maxbb state machine over df.

    Returns (events, atr_series): events maps bar index -> (side, kind,
    stars) after applying the old same-bar priority; atr_series is the
    old Pine-style ATR(14) list (NaN where not yet valid).
    """
    p = dict(DEFAULT_PARAMS)
    if params:
        p.update(params)
    n = len(df)
    if n == 0:
        return {}, []

    open_ = [float(v) for v in df["open"].astype(float)]
    high = [float(v) for v in df["high"].astype(float)]
    low = [float(v) for v in df["low"].astype(float)]
    close = [float(v) for v in df["close"].astype(float)]
    hl2 = [(h + l) / 2 for h, l in zip(high, low)]

    short_ma = _ma_by_type(close, int(p["shortLen"]), str(p["maType"]))
    long_ma = _ma_by_type(close, int(p["longLen"]), str(p["maType"]))
    bb_basis = _sma_arr(close, int(p["bbLen"]))
    bb_dev = [v * float(p["bbMult"]) if _is_finite(v) else math.nan
              for v in _stdev_arr(close, int(p["bbLen"]))]
    bb_upper = [b + d if _is_finite(b) and _is_finite(d) else math.nan
                for b, d in zip(bb_basis, bb_dev)]
    bb_lower = [b - d if _is_finite(b) and _is_finite(d) else math.nan
                for b, d in zip(bb_basis, bb_dev)]
    fast_ema = _ema_arr(close, int(p["fastLen"]))
    ao_fast = _sma_arr(hl2, int(p["aoFastLen"]))
    ao_slow = _sma_arr(hl2, int(p["aoSlowLen"]))
    ao_val = [f - s if _is_finite(f) and _is_finite(s) else math.nan
              for f, s in zip(ao_fast, ao_slow)]
    atr = _atr_arr(open_, high, low, close, 14)  # old code hardcodes 14

    spread = [u - lo if _is_finite(u) and _is_finite(lo) else math.nan
              for u, lo in zip(bb_upper, bb_lower)]
    finite_spread = [s for s in spread if _is_finite(s)]
    spread_ma_raw = _sma_arr(finite_spread, int(p["sqzLen"]))
    spread_ma = [math.nan] * n
    k = 0
    for i in range(n):
        if _is_finite(spread[i]):
            if k < len(spread_ma_raw):
                spread_ma[i] = spread_ma_raw[k]
            k += 1
    width_pc = [s / m * 100 if _is_finite(s) and _is_finite(m) and m > 0
                else math.nan for s, m in zip(spread, spread_ma)]
    squeeze = [_is_finite(v) and v <= float(p["sqzPct"]) for v in width_pc]

    s = {
        "segDir": 0,
        "dipWatch": False, "dipPierced": False, "dipHasBody": False,
        "dipRearmed": False, "dipDepth": 0.0, "dipBar": -1,
        "dipPrice": math.nan, "dipBarBody": math.nan, "dipBarWick": math.nan,
        "dipBodyClose": math.nan, "dipLastNew": -1, "dipDone": False,
        "ripWatch": False, "ripPierced": False, "ripHasBody": False,
        "ripRearmed": False, "ripDepth": 0.0, "ripBar": -1,
        "ripPrice": math.nan, "ripBarBody": math.nan, "ripBarWick": math.nan,
        "ripBodyClose": math.nan, "ripLastNew": -1, "ripDone": False,
        "lastDipSig": -1, "lastRipSig": -1,
        "lastDipPrice": math.nan, "lastRipPrice": math.nan,
    }

    def nz(v, d):
        return v if _is_finite(v) else d

    events: List[Tuple[int, str, str, int]] = []

    for i in range(1, n):
        if not all(_is_finite(v) for v in (short_ma[i], long_ma[i],
                                           bb_basis[i], bb_upper[i],
                                           bb_lower[i], fast_ema[i], atr[i])):
            continue

        trend_up = short_ma[i] > long_ma[i]
        trend_down = short_ma[i] < long_ma[i]
        slope_len = int(p["slopeLen"])
        slope_up = (_is_finite(long_ma[i - slope_len])
                    and long_ma[i] > long_ma[i - slope_len])
        slope_dn = (_is_finite(long_ma[i - slope_len])
                    and long_ma[i] < long_ma[i - slope_len])
        up_regime = trend_up and slope_up
        dn_regime = trend_down and slope_dn
        ma_bullish = short_ma[i] > short_ma[i - 1] and trend_up
        ma_bearish = short_ma[i] < short_ma[i - 1] and trend_down

        flip_up = up_regime and s["segDir"] != 1
        flip_dn = dn_regime and s["segDir"] != -1
        if flip_up or flip_dn:
            s["segDir"] = 1 if flip_up else -1
            s.update({"dipWatch": False, "dipPierced": False,
                      "dipHasBody": False, "dipRearmed": False,
                      "dipDepth": 0.0, "dipBar": -1, "dipPrice": math.nan,
                      "dipBarBody": math.nan, "dipBarWick": math.nan,
                      "dipBodyClose": math.nan, "dipLastNew": -1,
                      "dipDone": False,
                      "ripWatch": False, "ripPierced": False,
                      "ripHasBody": False, "ripRearmed": False,
                      "ripDepth": 0.0, "ripBar": -1, "ripPrice": math.nan,
                      "ripBarBody": math.nan, "ripBarWick": math.nan,
                      "ripBodyClose": math.nan, "ripLastNew": -1,
                      "ripDone": False})

        body = abs(close[i] - open_[i])
        lower_wick = min(open_[i], close[i]) - low[i]
        upper_wick = high[i] - max(open_[i], close[i])
        ao_rising = (_is_finite(ao_val[i]) and _is_finite(ao_val[i - 1])
                     and ao_val[i] > ao_val[i - 1])

        raw_buy = _crossover(fast_ema, bb_basis, i) and close[i] > bb_basis[i]
        raw_sell = (_crossunder(fast_ema, bb_basis, i)
                    and close[i] < bb_basis[i])
        buy_sig = (raw_buy and (not p["useAO"] or ao_rising)
                   and (not p["useBBIn"] or close[i] < bb_upper[i])
                   and (not p["useSqz"] or not squeeze[i])
                   and (not p["useTrd"] or trend_up))
        sell_sig = (raw_sell and (not p["useAO"] or not ao_rising)
                    and (not p["useBBIn"] or close[i] > bb_lower[i])
                    and (not p["useSqz"] or not squeeze[i])
                    and (not p["useTrd"] or trend_down))
        if buy_sig:
            events.append((i, "buy", "breakout", 0))
        if sell_sig:
            events.append((i, "sell", "breakout", 0))

        is_wide = _is_finite(width_pc[i]) and width_pc[i] > float(p["widePct"])
        tol = atr[i] * float(p["tolATR"])
        big_wick = atr[i] * float(p["bigWickATR"])

        # --- dip (抄底) piercing tracker --------------------------------
        if s["segDir"] != 0 and not s["dipDone"]:
            if low[i] < bb_lower[i]:
                s["dipWatch"] = True
                s["dipPierced"] = True
            elif (p["usePullback"] and trend_up and low[i] < bb_basis[i]
                    and not s["dipWatch"]):
                s["dipWatch"] = True
            if (s["dipWatch"] and not s["dipPierced"]
                    and close[i] > bb_basis[i]):
                s["dipWatch"] = False
            if s["dipPierced"]:
                is_body = p["bodyBreakOn"] and close[i] < bb_lower[i]
                if is_body:
                    if (not s["dipHasBody"]
                            or close[i] <= nz(s["dipBodyClose"], 1e10) + tol):
                        s["dipHasBody"] = True
                        s["dipBodyClose"] = close[i]
                        s["dipDepth"] = max(s["dipDepth"],
                                            bb_lower[i] - low[i])
                        s["dipBar"] = i
                        s["dipPrice"] = low[i]
                        s["dipBarBody"] = body
                        s["dipBarWick"] = lower_wick
                        s["dipLastNew"] = i
                else:
                    dd = bb_lower[i] - low[i]
                    wick_ok = ((dd >= s["dipDepth"] + big_wick)
                               if s["dipHasBody"]
                               else (dd >= s["dipDepth"] - tol))
                    if wick_ok:
                        s["dipDepth"] = dd
                        s["dipBar"] = i
                        s["dipPrice"] = low[i]
                        s["dipBarBody"] = body
                        s["dipBarWick"] = lower_wick
                        s["dipLastNew"] = i
        # --- rip (摸顶) piercing tracker --------------------------------
        if s["segDir"] != 0 and not s["ripDone"]:
            if high[i] > bb_upper[i]:
                s["ripWatch"] = True
                s["ripPierced"] = True
            elif (p["usePullback"] and trend_down and high[i] > bb_basis[i]
                    and not s["ripWatch"]):
                s["ripWatch"] = True
            if (s["ripWatch"] and not s["ripPierced"]
                    and close[i] < bb_basis[i]):
                s["ripWatch"] = False
            if s["ripPierced"]:
                is_body = p["bodyBreakOn"] and close[i] > bb_upper[i]
                if is_body:
                    if (not s["ripHasBody"]
                            or close[i] >= nz(s["ripBodyClose"], -1e10) - tol):
                        s["ripHasBody"] = True
                        s["ripBodyClose"] = close[i]
                        s["ripDepth"] = max(s["ripDepth"],
                                            high[i] - bb_upper[i])
                        s["ripBar"] = i
                        s["ripPrice"] = high[i]
                        s["ripBarBody"] = body
                        s["ripBarWick"] = upper_wick
                        s["ripLastNew"] = i
                else:
                    dd = high[i] - bb_upper[i]
                    wick_ok = ((dd >= s["ripDepth"] + big_wick)
                               if s["ripHasBody"]
                               else (dd >= s["ripDepth"] - tol))
                    if wick_ok:
                        s["ripDepth"] = dd
                        s["ripBar"] = i
                        s["ripPrice"] = high[i]
                        s["ripBarBody"] = body
                        s["ripBarWick"] = upper_wick
                        s["ripLastNew"] = i

        prev_close = close[i - 1]
        prev_low = low[i - 1]
        prev_high = high[i - 1]
        reclaim_base = (close[i] > bb_lower[i]
                        and (low[i] <= bb_lower[i]
                             or prev_low <= bb_lower[i - 1]
                             or prev_close <= bb_lower[i - 1]))
        reject_base = (close[i] < bb_upper[i]
                       and (high[i] >= bb_upper[i]
                            or prev_high >= bb_upper[i - 1]
                            or prev_close >= bb_upper[i - 1]))
        dip_wait_ok = (int(p["waitBars"]) == 0
                       or (s["dipLastNew"] >= 0
                           and i - s["dipLastNew"] >= int(p["waitBars"])))
        rip_wait_ok = (int(p["waitBars"]) == 0
                       or (s["ripLastNew"] >= 0
                           and i - s["ripLastNew"] >= int(p["waitBars"])))

        dip_from_pull = bool(p["usePullback"]) and trend_up
        rip_from_pull = bool(p["usePullback"]) and trend_down
        dip_kind = ("顺势" if (dip_from_pull or up_regime)
                    else ("逆势" if dn_regime else "过渡"))
        rip_kind = ("顺势" if (rip_from_pull or dn_regime)
                    else ("逆势" if up_regime else "过渡"))
        dip_counter = dip_kind != "顺势"
        rip_counter = rip_kind != "顺势"
        dip_body_q = bool(p["bodyBreakOn"]) and s["dipHasBody"]
        rip_body_q = bool(p["bodyBreakOn"]) and s["ripHasBody"]
        wide_factor = float(p["wideDepthMul"]) if is_wide else 1.0
        dip_min_depth = (atr[i] * float(p["minDepthATR"]) * wide_factor
                         * (float(p["counterMul"]) if dip_counter else 1.0))
        rip_min_depth = (atr[i] * float(p["minDepthATR"]) * wide_factor
                         * (float(p["counterMul"]) if rip_counter else 1.0))
        dip_cool_ok = (s["dipRearmed"] or s["lastDipSig"] < 0
                       or i - s["lastDipSig"] > int(p["coolBars"]))
        rip_cool_ok = (s["ripRearmed"] or s["lastRipSig"] < 0
                       or i - s["lastRipSig"] > int(p["coolBars"]))
        dip_veto = bool(p["vetoDip"]) and ma_bearish and not dip_body_q
        rip_veto = bool(p["vetoRip"]) and ma_bullish and not rip_body_q

        dip_confirm = (s["dipPierced"] and s["dipBar"] >= 0
                       and not s["dipDone"] and dip_cool_ok and dip_wait_ok
                       and s["dipDepth"] >= dip_min_depth and reclaim_base
                       and not dip_veto)
        rip_confirm = (s["ripPierced"] and s["ripBar"] >= 0
                       and not s["ripDone"] and rip_cool_ok and rip_wait_ok
                       and s["ripDepth"] >= rip_min_depth and reject_base
                       and not rip_veto)

        dip_deep_ok = s["dipDepth"] >= atr[i] * float(p["starDepthATR"])
        dip_wick_ok = (s["dipBar"] >= 0 and (
            s["dipBarWick"] > float(p["mintick"]) * 5
            if s["dipBarBody"] <= float(p["mintick"]) * 5
            else s["dipBarWick"] >= s["dipBarBody"] * float(p["starWickRatio"])))
        dip_recov_ok = (_is_finite(spread[i]) and spread[i] > 0
                        and (close[i] - bb_lower[i]) / spread[i] * 100
                        >= float(p["starRecovPct"]))
        dip_hq = True if dip_body_q else (dip_deep_ok
                                          and (dip_wick_ok or dip_recov_ok))
        rip_deep_ok = s["ripDepth"] >= atr[i] * float(p["starDepthATR"])
        rip_wick_ok = (s["ripBar"] >= 0 and (
            s["ripBarWick"] > float(p["mintick"]) * 5
            if s["ripBarBody"] <= float(p["mintick"]) * 5
            else s["ripBarWick"] >= s["ripBarBody"] * float(p["starWickRatio"])))
        rip_recov_ok = (_is_finite(spread[i]) and spread[i] > 0
                        and (bb_upper[i] - close[i]) / spread[i] * 100
                        >= float(p["starRecovPct"]))
        rip_hq = True if rip_body_q else (rip_deep_ok
                                          and (rip_wick_ok or rip_recov_ok))

        if dip_confirm:
            s["dipDone"] = True
            s["dipRearmed"] = False
            s["lastDipSig"] = i
            s["lastDipPrice"] = s["dipPrice"]
            if dip_hq or p["showOneStar"]:
                events.append((i, "buy", "dip", 2 if dip_hq else 1))
        if rip_confirm:
            s["ripDone"] = True
            s["ripRearmed"] = False
            s["lastRipSig"] = i
            s["lastRipPrice"] = s["ripPrice"]
            if rip_hq or p["showOneStar"]:
                events.append((i, "sell", "rip", 2 if rip_hq else 1))

        # --- re-arm rules -------------------------------------------------
        if (p["bodyRearm"] and p["bodyBreakOn"] and s["dipDone"]
                and close[i] < bb_lower[i]
                and (not _is_finite(s["lastDipPrice"])
                     or close[i] < s["lastDipPrice"])):
            s.update({"dipDone": False, "dipRearmed": True, "dipWatch": True,
                      "dipPierced": True, "dipHasBody": True,
                      "dipBodyClose": close[i],
                      "dipDepth": bb_lower[i] - low[i], "dipBar": i,
                      "dipPrice": low[i], "dipBarBody": body,
                      "dipBarWick": lower_wick, "dipLastNew": i})
        if (p["bodyRearm"] and p["bodyBreakOn"] and s["ripDone"]
                and close[i] > bb_upper[i]
                and (not _is_finite(s["lastRipPrice"])
                     or close[i] > s["lastRipPrice"])):
            s.update({"ripDone": False, "ripRearmed": True, "ripWatch": True,
                      "ripPierced": True, "ripHasBody": True,
                      "ripBodyClose": close[i],
                      "ripDepth": high[i] - bb_upper[i], "ripBar": i,
                      "ripPrice": high[i], "ripBarBody": body,
                      "ripBarWick": upper_wick, "ripLastNew": i})
        if s["dipDone"] and _crossover(close, bb_basis, i):
            s.update({"dipDone": False, "dipWatch": False,
                      "dipPierced": False, "dipHasBody": False,
                      "dipRearmed": False, "dipDepth": 0.0, "dipBar": -1,
                      "dipPrice": math.nan, "dipBarBody": math.nan,
                      "dipBarWick": math.nan, "dipBodyClose": math.nan,
                      "dipLastNew": -1})
        if s["ripDone"] and _crossunder(close, bb_basis, i):
            s.update({"ripDone": False, "ripWatch": False,
                      "ripPierced": False, "ripHasBody": False,
                      "ripRearmed": False, "ripDepth": 0.0, "ripBar": -1,
                      "ripPrice": math.nan, "ripBarBody": math.nan,
                      "ripBarWick": math.nan, "ripBodyClose": math.nan,
                      "ripLastNew": -1})

    # Same-bar priority, exactly as the old verdict selection: stable sort
    # by rank over the append order (breakout, dip, rip).
    chosen: Dict[int, Tuple[str, str, int]] = {}
    by_bar: Dict[int, List[Tuple[int, str, str, int]]] = {}
    for e in events:
        by_bar.setdefault(e[0], []).append(e)
    for bar_i, bar_events in by_bar.items():
        if bar_i < 129:
            # Old evaluate() refused verdicts on < 130 bars of history
            # (port note 4). The state above still processed the bar.
            continue
        best = sorted(bar_events, key=_event_rank)[0]
        chosen[bar_i] = (best[1], best[2], best[3])
    return chosen, atr


# ---------------------------------------------------------------------------
# Strategy class (new-app BaseStrategy contract)
# ---------------------------------------------------------------------------

class BbaweFusionStrategy(BaseStrategy):
    """MA Cross x BBAWE fusion (port of the old maxbb_fusion_v21).

    Signals fire only on the old code's event bars (mid-band breakout /
    dip / rip, star-rated). SL/TP are the flagged new-app ATR additions
    described in the module docstring; the old strategy had none.
    """

    name = "bbawe_fusion"
    description = ("MA Cross x BBAWE 融合（移植自旧 Luna 体系 maxbb v21）："
                   "EMA50/100 趋势体制 + 布林带 + AO 过滤的中轨突破，"
                   "以及刺穿下/上轨的抄底/摸顶星级信号。")
    default_params = DEFAULT_PARAMS

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or len(df) == 0:
            return super().generate_signals(df)

        out = self.empty_signals(df)
        events, atr_list = compute_events(df, self.params)
        if not events:
            return self.finalize_signals(out)

        sl_mult = float(self.get_param("sl_atr_mult",
                                       DEFAULT_PARAMS["sl_atr_mult"]))
        tp_mult = float(self.get_param("tp_atr_mult",
                                       DEFAULT_PARAMS["tp_atr_mult"]))
        close = df["close"].astype(float)
        atr_s = pd.Series(atr_list, index=df.index, dtype=float)

        signal = pd.Series(0, index=df.index, dtype=int)
        for bar_i, (side, _kind, _stars) in events.items():
            signal.iloc[bar_i] = 1 if side == "buy" else -1
        out["signal"] = signal

        long_sig = out["signal"] == 1
        short_sig = out["signal"] == -1
        out.loc[long_sig, "sl_price"] = close - sl_mult * atr_s
        out.loc[long_sig, "tp_price"] = close + tp_mult * atr_s
        out.loc[short_sig, "sl_price"] = close + sl_mult * atr_s
        out.loc[short_sig, "tp_price"] = close - tp_mult * atr_s

        # finalize_signals zeroes any signal whose SL came out NaN
        # (hard-SL safety rule).
        return self.finalize_signals(out)


# The old committee registered this strategy under the key "maxbb".
MaxbbFusionStrategy = BbaweFusionStrategy
