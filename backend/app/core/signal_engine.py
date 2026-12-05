"""Standardized signal engine for gold-quant-app.

Wraps BaseStrategy instances (project contract: generate_signals(df) -> df
with signal / sl_price / tp_price columns) and emits STANDARDIZED signal
dicts that the signal panel, the AutoTrader and the audit log all consume:

    {
        "symbol":      "XAUUSD",
        "timeframe":   "M5",
        "strategy":    "ema_atr_trend",
        "magic":       51002,
        "direction":   1,                # 1 = long, -1 = short
        "entry_price": 2650.50,          # close of the signal bar
        "sl_price":    2644.10,          # hard stop (mandatory, see below)
        "tp_price":    2663.30,          # may be None if strategy gave none
        "rr":          2.00,             # |tp-entry| / |entry-sl|, None if no TP
        "confidence":  0.80,             # 0..1, rule-based, see below
        "strength":    0.80,             # alias of the rule-based confidence
        "suggested_lot": 0.01,           # fixed paper default; not risk sizing
        "reason":      "…中文理由…",      # which indicators fired, in Chinese
        "created_at":  "2026-11-23T01:35:00+00:00",   # signal bar time
        "factors":     ["…", …],         # per-condition audit trail
    }

Confidence is RULE-BASED and explainable — never invented, never from a
model. Every point comes from a named, checkable condition and is listed
in ``factors`` with its contribution:

    base      策略本身触发信号                       +0.40
    trend     收盘价在 EMA(slow) 的信号同侧           +0.15
    ma_align  EMA(fast) 与 EMA(slow) 排列与信号同向   +0.15
    rsi_room  做多 RSI 未超买 / 做空 RSI 未超卖       +0.10
    rr        RR >= 1.5                              +0.10
              RR >= 2.5                              +0.05 (extra)
    session   处于伦敦/纽约等活跃时段                 +0.05
    vol       ATR 分位在健康区间 (25%~75%)            +0.05
    vol_high  ATR 分位 > 高阈值 (默认 95%)            -0.20 (降权, 可配为拦截)
    mtf       高周期同向共振                         +0.15 (apply_mtf_resonance)
    mtf       高周期反向冲突                         -0.25 (apply_mtf_resonance)

Filters (a blocked signal is dropped unless include_blocked=True):
    * no hard SL            -> dropped always (project safety rule)
    * volatility too low    -> ATR percentile < low threshold (default 10%)
                               means a dead/choppy market: blocked
                               (configurable via vol_block_low)
    * volatility extreme    -> downgraded by default; vol_block_high=True
                               turns it into a block
    * session               -> require_session=True blocks signals outside
                               the configured active sessions

Multi-timeframe resonance: apply_mtf_resonance(primary, secondary) takes
standardized signal dicts (or a signals DataFrame) from a second timeframe
and boosts / lowers each primary signal's confidence when the latest
secondary direction at-or-before the primary bar agrees / conflicts.

Pure pandas / numpy / stdlib. This module never places orders and never
imports anything from ~/workspace/mt5-trader.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

__all__ = [
    "SignalEngine",
    "SignalEngineConfig",
    "apply_mtf_resonance",
    "volatility_state",
]

# ---------------------------------------------------------------------------
# Reuse the project's session filter / ATR / EMA helpers (strategies/base.py).
# Import-guarded so this module also works when loaded standalone by file path.
# ---------------------------------------------------------------------------
try:  # package context: app.core.signal_engine
    from ..strategies.base import SESSIONS, atr as _base_atr
    from ..strategies.base import ema as _base_ema
    from ..strategies.base import session_mask as _base_session_mask
except Exception:  # pragma: no cover - fallback import paths
    try:
        from app.strategies.base import SESSIONS, atr as _base_atr
        from app.strategies.base import ema as _base_ema
        from app.strategies.base import session_mask as _base_session_mask
    except Exception:
        SESSIONS = {
            "asia": (0, 9),
            "london": (7, 16),
            "new_york": (13, 22),
            "london_ny_overlap": (13, 16),
        }
        _base_atr = None
        _base_ema = None
        _base_session_mask = None


def _ema(series: pd.Series, period: int) -> pd.Series:
    if _base_ema is not None:
        return _base_ema(series.astype(float), int(period))
    return series.astype(float).ewm(span=int(period), adjust=False,
                                    min_periods=int(period)).mean()


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    if _base_atr is not None:
        return _base_atr(df, int(period))
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_close).abs(),
                    (low - prev_close).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / int(period), adjust=False,
                  min_periods=int(period)).mean()


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI (pandas only)."""
    delta = close.astype(float).diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / int(period), adjust=False,
                        min_periods=int(period)).mean()
    avg_loss = loss.ewm(alpha=1.0 / int(period), adjust=False,
                        min_periods=int(period)).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # avg_loss == 0 and avg_gain > 0 -> RSI 100; both 0 -> 50 (flat market).
    rsi = rsi.where(avg_loss != 0, 100.0)
    flat = (avg_gain == 0) & (avg_loss == 0)
    return rsi.where(~flat, 50.0)


def _session_active_mask(df: pd.DataFrame,
                         sessions: Sequence[str]) -> pd.Series:
    """OR of the named session masks (reuses base.session_mask)."""
    mask = pd.Series(False, index=df.index)
    for name in sessions:
        if name not in SESSIONS:
            continue
        start, end = SESSIONS[name]
        if _base_session_mask is not None:
            m = _base_session_mask(df, int(start), int(end))
        else:  # fallback: hour-of-day from the time column / index
            if "time" in df.columns:
                hours = pd.to_datetime(df["time"], errors="coerce",
                                       utc=True).dt.hour
            elif isinstance(df.index, pd.DatetimeIndex):
                hours = pd.Series(df.index.hour, index=df.index)
            else:
                hours = pd.Series([np.nan] * len(df), index=df.index)
            if start == end:
                m = hours.notna()
            elif start < end:
                m = (hours >= start) & (hours < end)
            else:
                m = (hours >= start) | (hours < end)
            m = m.fillna(False).astype(bool)
        mask = mask | m.reindex(df.index).fillna(False).astype(bool)
    return mask


def _fmt_time(value: Any) -> str:
    """Normalize a bar timestamp to an ISO-8601 string."""
    if value is None:
        return datetime.now(timezone.utc).isoformat()
    try:
        ts = pd.to_datetime(value, utc=True)
        if pd.isna(ts):
            return datetime.now(timezone.utc).isoformat()
        return ts.isoformat()
    except Exception:
        return str(value)


def _parse_time(value: Any) -> Optional[pd.Timestamp]:
    try:
        ts = pd.to_datetime(value, utc=True)
        return None if pd.isna(ts) else ts
    except Exception:
        return None


def _finite_number(value: Any) -> Optional[float]:
    """Convert a scalar to float, rejecting NaN and infinities."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------------------
# Volatility filter
# ---------------------------------------------------------------------------

def volatility_state(atr_value: float, atr_history: pd.Series,
                     low_pct: float = 10.0, high_pct: float = 95.0) -> Dict[str, Any]:
    """Classify current volatility by ATR percentile within its history.

    Returns {atr, percentile (0..100 or None), state: low|normal|high|unknown}.
    Percentile = share of history values <= current ATR * 100.
    """
    if atr_value is None or not np.isfinite(atr_value):
        return {"atr": None, "percentile": None, "state": "unknown"}
    if atr_value <= 0:
        # Zero range bars = dead market by definition (percentile math on an
        # all-zero history would otherwise misleadingly report 100%).
        return {"atr": 0.0, "percentile": 0.0, "state": "low"}
    hist = pd.to_numeric(atr_history, errors="coerce").dropna()
    if len(hist) < 20:
        return {"atr": float(atr_value), "percentile": None, "state": "unknown"}
    pct = float((hist <= atr_value).mean() * 100.0)
    if pct < float(low_pct):
        state = "low"
    elif pct > float(high_pct):
        state = "high"
    else:
        state = "normal"
    return {"atr": float(atr_value), "percentile": round(pct, 1), "state": state}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass
class SignalEngineConfig:
    ema_fast: int = 20
    ema_slow: int = 50
    rsi_period: int = 14
    rsi_long_max: float = 70.0     # long gets the RSI point only below this
    rsi_short_min: float = 30.0    # short gets the RSI point only above this
    atr_period: int = 14
    atr_lookback: int = 100        # bars of ATR history for the percentile
    vol_low_pct: float = 10.0      # below -> dead market
    vol_high_pct: float = 95.0     # above -> extreme volatility
    vol_block_low: bool = True     # block signals in dead volatility
    vol_block_high: bool = False   # True: block; False: downgrade -0.20
    vol_healthy_range: Tuple[float, float] = (25.0, 75.0)  # +0.05 inside
    active_sessions: Tuple[str, ...] = ("london", "new_york",
                                        "london_ny_overlap")
    require_session: bool = False  # True: block outside active sessions
    rr_good: float = 1.5
    rr_great: float = 2.5
    mtf_agree_bonus: float = 0.15
    mtf_conflict_penalty: float = 0.25
    min_confidence: float = 0.0    # signals below this are dropped

    # point values (single source of truth for the confidence model)
    pts_base: float = 0.40
    pts_trend: float = 0.15
    pts_ma_align: float = 0.15
    pts_rsi_room: float = 0.10
    pts_rr_good: float = 0.10
    pts_rr_great: float = 0.05
    pts_session: float = 0.05
    pts_vol_healthy: float = 0.05
    pts_vol_extreme: float = -0.20

    @classmethod
    def from_any(cls, cfg: Union["SignalEngineConfig", dict, None]) \
            -> "SignalEngineConfig":
        if cfg is None:
            return cls()
        if isinstance(cfg, cls):
            return cfg
        if isinstance(cfg, dict):
            known = {f for f in cls.__dataclass_fields__}
            return cls(**{k: v for k, v in cfg.items() if k in known})
        raise TypeError("config must be SignalEngineConfig, dict or None")


# ---------------------------------------------------------------------------
# Multi-timeframe resonance
# ---------------------------------------------------------------------------

def _direction_series_from_df(df: pd.DataFrame) -> pd.Series:
    """Latest-direction lookup series from a signals DataFrame."""
    if df is None or len(df) == 0 or "signal" not in df.columns:
        return pd.Series(dtype=float)
    sig = pd.to_numeric(df["signal"], errors="coerce").fillna(0).astype(int)
    if "time" in df.columns:
        times = pd.to_datetime(df["time"], errors="coerce", utc=True)
        s = pd.Series(sig.values, index=times)
        return s[s.index.notna()].sort_index()
    return pd.Series(sig.values)


def _latest_direction(source: Any, when: Optional[pd.Timestamp]) -> Optional[int]:
    """Direction (1/-1) of the latest signal in `source` at or before `when`.

    `source` may be: list of standardized signal dicts, or a signals
    DataFrame with signal (+time) columns. Returns None when there is no
    signal at-or-before `when` (neutral — no resonance adjustment).
    """
    if source is None:
        return None
    if isinstance(source, pd.DataFrame):
        s = _direction_series_from_df(source)
        if len(s) == 0:
            return None
        if isinstance(s.index, pd.DatetimeIndex) and when is not None:
            s = s[s.index <= when]
        nz = s[s != 0]
        return int(nz.iloc[-1]) if len(nz) else None
    # list of standardized dicts
    best: Optional[int] = None
    best_time: Optional[pd.Timestamp] = None
    for item in source:
        if not isinstance(item, dict):
            continue
        d = item.get("direction")
        if d not in (1, -1):
            continue
        t = _parse_time(item.get("created_at"))
        if when is not None and t is not None and t > when:
            continue
        if best is None or (t is not None and (best_time is None or t >= best_time)):
            best, best_time = int(d), t
    return best


def apply_mtf_resonance(primary_signals: List[dict], secondary_source: Any,
                        agree_bonus: float = 0.15,
                        conflict_penalty: float = 0.25,
                        secondary_timeframe: str = "高周期") -> List[dict]:
    """Boost / lower confidence of standardized signals by MTF resonance.

    For each primary signal, the latest secondary direction at-or-before
    the primary bar decides: same direction -> +agree_bonus and a
    「多周期共振」 note; opposite -> -conflict_penalty and a 「多周期冲突」
    note; no secondary signal -> unchanged (neutral). Confidence stays in
    [0.05, 1.0] for signals that survive resonance. Inputs are not mutated.
    """
    out: List[dict] = []
    for sig in primary_signals:
        s = dict(sig)
        factors = list(s.get("factors") or [])
        when = _parse_time(s.get("created_at"))
        other = _latest_direction(secondary_source, when)
        conf = float(s.get("confidence") or 0.0)
        if other is not None and other == s.get("direction"):
            conf = min(1.0, conf + float(agree_bonus))
            note = (f"多周期共振：{secondary_timeframe}同向 "
                    f"(+{agree_bonus:.2f})")
            factors.append(note)
            s["reason"] = (s.get("reason", "").rstrip("。") + "；" + note + "。")
        elif other is not None:
            conf = max(0.05, conf - float(conflict_penalty))
            note = (f"多周期冲突：{secondary_timeframe}反向，降权 "
                    f"(-{conflict_penalty:.2f})")
            factors.append(note)
            s["reason"] = (s.get("reason", "").rstrip("。") + "；" + note + "。")
        s["confidence"] = round(conf, 2)
        # Strength shares the same explainable score, including MTF changes.
        s["strength"] = s["confidence"]
        s.setdefault("suggested_lot", 0.01)
        if s.get("blocked"):
            s["confidence"] = s["strength"] = 0.0
            s["suggested_lot"] = 0.0
        s["factors"] = factors
        out.append(s)
    return out


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class SignalEngine:
    """Wrap strategy instances and emit standardized signal dicts."""

    def __init__(self,
                 strategies: Optional[Union[Sequence[Any], Dict[str, Any]]] = None,
                 config: Union[SignalEngineConfig, dict, None] = None,
                 timeframe: str = "M5",
                 symbol: Optional[str] = None):
        self.config = SignalEngineConfig.from_any(config)
        self.timeframe = timeframe or "M5"
        self.symbol = symbol
        self.strategies: Dict[str, Any] = {}
        if strategies is not None:
            if isinstance(strategies, dict):
                for name, strat in strategies.items():
                    self.register(strat, name=name)
            else:
                for strat in strategies:
                    self.register(strat)

    # -- registry -----------------------------------------------------------
    def register(self, strategy: Any, name: Optional[str] = None) -> str:
        key = name or getattr(strategy, "name", None) \
            or type(strategy).__name__
        self.strategies[str(key)] = strategy
        return str(key)

    # -- indicator context ----------------------------------------------------
    def _context(self, df: pd.DataFrame) -> Dict[str, Any]:
        close = df["close"].astype(float)
        return {
            "ema_fast": _ema(close, self.config.ema_fast),
            "ema_slow": _ema(close, self.config.ema_slow),
            "rsi": _rsi(close, self.config.rsi_period),
            "atr": _atr(df, self.config.atr_period),
            "session": _session_active_mask(df, self.config.active_sessions),
        }

    # -- one bar -> one standardized signal (or None / blocked marker) --------
    def _build_signal(self, *, strategy_name: str, strategy: Any,
                      df: pd.DataFrame, pos: int, row: pd.Series,
                      ctx: Dict[str, Any], timeframe: str,
                      include_blocked: bool) -> Optional[dict]:
        cfg = self.config
        raw_direction = _finite_number(row.get("signal"))
        if raw_direction is None or not raw_direction.is_integer():
            return None
        direction = int(raw_direction)
        if direction not in (1, -1):
            return None
        entry = _finite_number(df["close"].iloc[pos])
        if entry is None or entry <= 0:
            return None
        sl = _finite_number(row.get("sl_price"))
        tp = _finite_number(row.get("tp_price"))

        factors: List[str] = []
        blocked_reason: Optional[str] = None

        # Safety rule: no valid hard SL on the correct side -> never a signal.
        if sl is None or sl <= 0 or (direction > 0 and sl >= entry) \
                or (direction < 0 and sl <= entry):
            if include_blocked:
                factors.append("拦截：缺失有效硬止损")
                blocked_reason = "缺失有效硬止损"
            else:
                return None

        invalid_tp = tp is not None and (
            (direction > 0 and tp <= entry) or
            (direction < 0 and tp >= entry)
        )
        if invalid_tp:
            tp = None

        rr: Optional[float] = None
        if tp is not None and sl is not None and abs(entry - sl) > 0:
            rr = round(abs(tp - entry) / abs(entry - sl), 2)

        conf = cfg.pts_base
        strat_label = getattr(strategy, "description", "") or strategy_name
        factors.append(f"策略触发：{strategy_name} 做{'多' if direction > 0 else '空'} "
                       f"(基础 +{cfg.pts_base:.2f})")

        # trend alignment: close vs slow EMA
        ema_slow = ctx["ema_slow"].iloc[pos]
        if pd.notna(ema_slow):
            if (direction > 0 and entry > ema_slow) or \
                    (direction < 0 and entry < ema_slow):
                conf += cfg.pts_trend
                factors.append(f"趋势同向：价格在 EMA{cfg.ema_slow} "
                               f"{'上方' if direction > 0 else '下方'} "
                               f"(+{cfg.pts_trend:.2f})")
            else:
                factors.append(f"趋势逆向：价格在 EMA{cfg.ema_slow} 反侧 (+0.00)")
        # MA alignment: fast vs slow
        ema_fast = ctx["ema_fast"].iloc[pos]
        if pd.notna(ema_fast) and pd.notna(ema_slow):
            if (direction > 0 and ema_fast > ema_slow) or \
                    (direction < 0 and ema_fast < ema_slow):
                conf += cfg.pts_ma_align
                factors.append(f"均线排列同向：EMA{cfg.ema_fast} 与 EMA{cfg.ema_slow} "
                               f"{'多头' if direction > 0 else '空头'}排列 "
                               f"(+{cfg.pts_ma_align:.2f})")
            else:
                factors.append("均线排列反向 (+0.00)")
        # RSI room
        rsi_v = ctx["rsi"].iloc[pos]
        if pd.notna(rsi_v):
            has_room = (direction > 0 and rsi_v < cfg.rsi_long_max) or \
                (direction < 0 and rsi_v > cfg.rsi_short_min)
            if has_room:
                conf += cfg.pts_rsi_room
                factors.append(f"RSI={rsi_v:.1f} 未{'超买' if direction > 0 else '超卖'} "
                               f"(+{cfg.pts_rsi_room:.2f})")
            else:
                factors.append(f"RSI={rsi_v:.1f} 已{'超买' if direction > 0 else '超卖'} (+0.00)")
        # RR quality
        if rr is not None and rr >= cfg.rr_good:
            conf += cfg.pts_rr_good
            factors.append(f"盈亏比 RR={rr:.2f} ≥ {cfg.rr_good} (+{cfg.pts_rr_good:.2f})")
            if rr >= cfg.rr_great:
                conf += cfg.pts_rr_great
                factors.append(f"盈亏比优秀 RR ≥ {cfg.rr_great} (+{cfg.pts_rr_great:.2f})")
        elif rr is None:
            if invalid_tp:
                factors.append("止盈价在错误方向，RR 记空 (+0.00)")
            else:
                factors.append("策略未给止盈，RR 记空 (+0.00)")
        else:
            factors.append(f"盈亏比偏低 RR={rr:.2f} (+0.00)")
        # session
        in_sess = bool(ctx["session"].iloc[pos]) if len(ctx["session"]) else False
        if in_sess:
            conf += cfg.pts_session
            factors.append(f"活跃时段（伦敦/纽约）(+{cfg.pts_session:.2f})")
        elif cfg.require_session:
            blocked_reason = blocked_reason or "非活跃时段（时段过滤）"
            factors.append("拦截：非活跃时段")
        else:
            factors.append("非活跃时段 (+0.00)")
        # volatility (ATR percentile over trailing lookback)
        atr_series = ctx["atr"]
        atr_v = atr_series.iloc[pos]
        hist = atr_series.iloc[max(0, pos - cfg.atr_lookback + 1):pos + 1]
        vol = volatility_state(atr_v if pd.notna(atr_v) else None, hist,
                               cfg.vol_low_pct, cfg.vol_high_pct)
        if vol["state"] == "low":
            factors.append(f"波动率过低：ATR 分位 {vol['percentile']}% < {cfg.vol_low_pct}%"
                           "（死水行情）")
            if cfg.vol_block_low:
                blocked_reason = blocked_reason or "波动率过低（ATR 分位低于阈值）"
        elif vol["state"] == "high":
            if cfg.vol_block_high:
                blocked_reason = blocked_reason or "波动率极端（ATR 分位高于阈值）"
                factors.append(f"拦截：波动率极端，ATR 分位 {vol['percentile']}%")
            else:
                conf += cfg.pts_vol_extreme
                factors.append(f"波动率极端：ATR 分位 {vol['percentile']}% "
                               f"({cfg.pts_vol_extreme:+.2f})")
        elif vol["state"] == "normal":
            lo, hi = cfg.vol_healthy_range
            if lo <= vol["percentile"] <= hi:
                conf += cfg.pts_vol_healthy
                factors.append(f"波动率健康：ATR 分位 {vol['percentile']:.0f}% "
                               f"(+{cfg.pts_vol_healthy:.2f})")
            else:
                factors.append(f"波动率正常：ATR 分位 {vol['percentile']:.0f}% (+0.00)")
        else:
            factors.append("波动率数据不足，未调整 (+0.00)")

        conf = round(float(min(1.0, max(0.0, conf))), 2)
        if blocked_reason is None and conf < cfg.min_confidence:
            blocked_reason = f"置信度 {conf:.2f} 低于门槛 {cfg.min_confidence:.2f}"
            factors.append("拦截：置信度低于门槛")

        reason = "；".join(factors) + "。"
        out = {
            "symbol": self.symbol or getattr(strategy, "symbol", None) or "XAUUSD",
            "timeframe": timeframe,
            "strategy": strategy_name,
            "magic": int(getattr(strategy, "magic_number",
                                 getattr(strategy, "magic", 0)) or 0),
            "direction": direction,
            "entry_price": round(entry, 5),
            "sl_price": (round(sl, 5) if sl is not None else None),
            "tp_price": (round(tp, 5) if tp is not None else None),
            "rr": rr,
            "confidence": conf,
            "strength": conf,
            # No position-sizing model is used here. This is the project's
            # fixed paper default, subject to risk checks before any order.
            "suggested_lot": 0.01,
            "reason": reason,
            "created_at": _fmt_time(df["time"].iloc[pos]) if "time" in df.columns
                          else _fmt_time(df.index[pos]),
            "factors": factors,
        }
        # Carry an explicitly supplied strategy sizing hint through the
        # standardized signal so the execution path can submit it to the
        # existing RiskManager gate. Built-in strategies without a hint keep
        # the historical fixed-lot behavior.
        lot_hint = _finite_number(row.get("requested_lot"))
        if lot_hint is None:
            lot_hint = _finite_number(row.get("intended_lot"))
        if lot_hint is not None:
            out["requested_lot"] = lot_hint
        if blocked_reason is not None:
            if not include_blocked:
                return None
            out["blocked"] = True
            out["block_reason"] = blocked_reason
            out["confidence"] = 0.0
            out["strength"] = 0.0
            out["suggested_lot"] = 0.0
        return out

    # -- main entry points ------------------------------------------------------
    def generate(self, df: pd.DataFrame, timeframe: Optional[str] = None,
                 include_blocked: bool = False) -> List[dict]:
        """Run every registered strategy over df and return standardized
        signal dicts (chronological per strategy, strategies in register
        order). Blocked signals are dropped unless include_blocked=True,
        in which case they carry blocked=True + block_reason and
        confidence=0.0."""
        if df is None or len(df) == 0:
            return []
        tf = timeframe or self.timeframe
        ctx = self._context(df)
        results: List[dict] = []
        for name, strategy in self.strategies.items():
            sig_df = strategy.generate_signals(df)
            if sig_df is None or len(sig_df) == 0 or "signal" not in sig_df.columns:
                continue
            sig = pd.to_numeric(sig_df["signal"], errors="coerce").fillna(0).astype(int)
            for pos in range(len(sig_df)):
                if int(sig.iloc[pos]) == 0:
                    continue
                built = self._build_signal(strategy_name=name, strategy=strategy,
                                             df=df, pos=pos, row=sig_df.iloc[pos],
                                             ctx=ctx, timeframe=tf,
                                             include_blocked=include_blocked)
                if built is not None:
                    results.append(built)
        return results

    def latest(self, df: pd.DataFrame, timeframe: Optional[str] = None) \
            -> Optional[dict]:
        """Most recent unblocked standardized signal across strategies."""
        signals = self.generate(df, timeframe=timeframe)
        return signals[-1] if signals else None

    def generate_multi_timeframe(self, df_primary: pd.DataFrame,
                                 df_secondary: pd.DataFrame,
                                 timeframe_primary: Optional[str] = None,
                                 timeframe_secondary: str = "H1") -> List[dict]:
        """Generate on the primary timeframe, then apply MTF resonance
        against the secondary timeframe's own strategy signals."""
        primary = self.generate(df_primary, timeframe=timeframe_primary)
        secondary = self.generate(df_secondary, timeframe=timeframe_secondary)
        return apply_mtf_resonance(primary, secondary,
                                   agree_bonus=self.config.mtf_agree_bonus,
                                   conflict_penalty=self.config.mtf_conflict_penalty,
                                   secondary_timeframe=timeframe_secondary)


# Module-level convenience alias (same function, engine defaults).
def mtf_resonance(primary_signals: List[dict], secondary_source: Any,
                  **kwargs: Any) -> List[dict]:
    return apply_mtf_resonance(primary_signals, secondary_source, **kwargs)
