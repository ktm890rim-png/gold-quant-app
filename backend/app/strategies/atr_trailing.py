"""ATR trailing-stop component + wrapper strategy for gold-quant-app.

Two ways to use this module:

1. ``AtrTrailingStop`` — a standalone, strategy-agnostic component.
   Any strategy / the AutoTrader can own one instance and call
   ``trail_positions(tick, open_positions, atr_value=...)`` (or
   ``on_tick(...)``) on every tick to get stop-modify actions.

2. ``AtrTrailingWrapper`` — a ``BaseStrategy`` subclass that wraps
   another strategy. ``generate_signals`` delegates to the wrapped
   strategy (and caches the latest ATR from the bars it saw), while
   ``on_tick`` applies ATR trailing to the wrapper's own open
   positions. With no wrapped strategy it emits no entry signals but
   still trails positions opened under its magic — useful when the
   component is attached purely as a position manager.

Trailing rules (safety-first):
- A stop is only ever *tightened*, never widened, and never removed:
  every emitted action carries a valid ``new_sl > 0``.
- Long:  candidate = bid - atr_multiplier * ATR. Emitted only when the
  candidate is above the current SL by at least ``min_step`` and still
  below the current bid (a stop at/above market would close instantly).
- Short: candidate = ask + atr_multiplier * ATR. Emitted only when the
  candidate is below the current SL by at least ``min_step`` and still
  above the current ask.
- Optional activation: trailing only starts once the position is in
  profit by ``activation_atr_mult * ATR`` (default 0 = always active).
- Optional break-even: once profit reaches ``breakeven_trigger_atr *
  ATR``, the stop is pulled to entry +/- ``breakeven_offset`` if that
  is tighter than the trailing candidate.

ATR source priority in ``on_tick``:
  tick["atr"] / tick["atr_value"]  >  per-position "atr"  >
  ATR computed from tick["bars"] / tick["df"] if present  >
  ATR cached by the last ``generate_signals`` call  >
  params["default_atr"] if configured.
If no ATR can be determined, no actions are emitted (never guess a stop).

Position dicts are read flexibly (MT5-style and internal-style keys):
direction via type/direction/side/action ("buy"/"sell", "long"/"short",
1/-1, MT5 0=buy/1=sell under "type"), entry via open_price/entry_price/
price_open, stop via sl/sl_price, target via tp/tp_price, id via
ticket/position_id.

This module never places orders and never imports anything from
~/workspace/mt5-trader; it only computes stop-modify intents that the
RiskManager / executor may act on.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

try:  # package import (normal backend use)
    from .base import BaseStrategy, atr as _atr_series
except ImportError:  # direct module load in tests / scripts
    from base import BaseStrategy, atr as _atr_series  # type: ignore

__all__ = ["AtrTrailingStop", "AtrTrailingWrapper", "AtrTrailingStrategy"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _as_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) else None


def _position_direction(pos: dict) -> int:
    """Return 1 (long), -1 (short) or 0 (unknown) for a position dict."""
    for key in ("direction", "side"):
        v = pos.get(key)
        if isinstance(v, str):
            v = v.strip().lower()
            if v in ("long", "buy", "bid"):
                return 1
            if v in ("short", "sell", "ask"):
                return -1
        elif v is not None:
            f = _as_float(v)
            if f is not None and f != 0:
                return 1 if f > 0 else -1
    v = pos.get("type")
    if isinstance(v, str):
        s = v.strip().lower()
        if "buy" in s or "long" in s:
            return 1
        if "sell" in s or "short" in s:
            return -1
    elif v is not None:
        # MT5 POSITION_TYPE: 0 = buy, 1 = sell.
        f = _as_float(v)
        if f == 0:
            return 1
        if f == 1:
            return -1
    v = pos.get("action")
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("buy", "long"):
            return 1
        if s in ("sell", "short"):
            return -1
    return 0


def _first_float(pos: dict, keys) -> Optional[float]:
    for k in keys:
        if k in pos:
            f = _as_float(pos.get(k))
            if f is not None:
                return f
    return None


def _tick_prices(tick: dict):
    """(bid, ask, mid) from a tick dict; missing sides fall back to mid."""
    bid = _first_float(tick, ("bid",))
    ask = _first_float(tick, ("ask",))
    mid = _first_float(tick, ("price", "close", "last", "mid"))
    if mid is None and bid is not None and ask is not None:
        mid = (bid + ask) / 2.0
    if bid is None:
        bid = mid
    if ask is None:
        ask = mid
    if mid is None and bid is not None:
        mid = bid
    return bid, ask, mid


# ---------------------------------------------------------------------------
# Standalone trailing-stop component
# ---------------------------------------------------------------------------

class AtrTrailingStop:
    """ATR trailing-stop calculator (no entry logic, stops only)."""

    def __init__(self, atr_period: int = 14, atr_multiplier: float = 2.0,
                 activation_atr_mult: float = 0.0,
                 min_step: float = 0.10,
                 use_breakeven: bool = False,
                 breakeven_trigger_atr: float = 1.0,
                 breakeven_offset: float = 0.0):
        self.atr_period = max(1, int(atr_period))
        self.atr_multiplier = float(atr_multiplier)
        if self.atr_multiplier <= 0:
            raise ValueError("atr_multiplier must be > 0")
        self.activation_atr_mult = float(activation_atr_mult)
        self.min_step = max(0.0, float(min_step))
        self.use_breakeven = bool(use_breakeven)
        self.breakeven_trigger_atr = float(breakeven_trigger_atr)
        self.breakeven_offset = float(breakeven_offset)

    # -- ATR -----------------------------------------------------------------
    def atr_value(self, df: pd.DataFrame) -> Optional[float]:
        """Latest ATR value from a bars DataFrame (None if unavailable)."""
        if df is None or len(df) == 0:
            return None
        try:
            series = _atr_series(df, self.atr_period)
        except Exception:
            return None
        if series is None or len(series) == 0:
            return None
        return _as_float(series.iloc[-1])

    # -- candidate stop --------------------------------------------------------
    def candidate_sl(self, position: dict, bid: Optional[float],
                     ask: Optional[float],
                     atr_value: Optional[float]) -> Optional[float]:
        """Tightened stop candidate for one position, or None to hold."""
        if atr_value is None or atr_value <= 0:
            return None
        direction = _position_direction(position)
        if direction == 0:
            return None
        entry = _first_float(position,
                             ("open_price", "entry_price", "price_open"))
        current_sl = _first_float(position, ("sl", "sl_price"))
        price = bid if direction > 0 else ask
        if price is None or price <= 0:
            return None

        distance = self.atr_multiplier * atr_value

        # Activation gate: wait until the trade has room to breathe.
        if entry is not None and self.activation_atr_mult > 0:
            profit = (price - entry) * direction
            if profit < self.activation_atr_mult * atr_value:
                return None

        if direction > 0:
            candidate = price - distance
            if self.use_breakeven and entry is not None:
                if price - entry >= self.breakeven_trigger_atr * atr_value:
                    candidate = max(candidate, entry + self.breakeven_offset)
            if candidate <= 0 or candidate >= price:
                return None
            if current_sl is not None and candidate <= current_sl + self.min_step:
                return None  # not a meaningful tightening
            if current_sl is None and candidate <= 0:
                return None
            return float(candidate)

        candidate = price + distance
        if self.use_breakeven and entry is not None:
            if entry - price >= self.breakeven_trigger_atr * atr_value:
                candidate = min(candidate, entry - self.breakeven_offset)
        if candidate <= price:
            return None
        if current_sl is not None and candidate >= current_sl - self.min_step:
            return None
        return float(candidate)

    # -- batch -------------------------------------------------------------------
    def trail_positions(self, tick: dict, open_positions: Optional[list],
                        atr_value: Optional[float] = None,
                        magic: Optional[int] = None) -> List[dict]:
        """Stop-modify actions for the given positions on this tick.

        If ``magic`` is given, only positions with that magic are trailed.
        ``atr_value`` may be omitted if the tick or each position carries
        an ATR, or if the tick carries bars to compute it from.
        """
        if not open_positions:
            return []
        tick = tick or {}
        bid, ask, _mid = _tick_prices(tick)
        if bid is None and ask is None:
            return []

        base_atr = atr_value
        if base_atr is None:
            base_atr = _first_float(tick, ("atr", "atr_value"))
        if base_atr is None:
            bars = tick.get("bars", tick.get("df"))
            if isinstance(bars, pd.DataFrame):
                base_atr = self.atr_value(bars)

        actions: List[dict] = []
        for pos in open_positions:
            if not isinstance(pos, dict):
                continue
            if magic is not None:
                pm = pos.get("magic", pos.get("magic_number"))
                if pm is None or int(pm) != int(magic):
                    continue
            pos_atr = base_atr
            if pos_atr is None:
                pos_atr = _first_float(pos, ("atr", "atr_value"))
            new_sl = self.candidate_sl(pos, bid, ask, pos_atr)
            if new_sl is None:
                continue
            action = BaseStrategy.modify_sl_action(
                pos, new_sl,
                reason=(f"atr_trail: ATR={pos_atr:.2f} "
                        f"x{self.atr_multiplier:g} -> SL {new_sl:.2f}"))
            if magic is not None:
                action["magic"] = int(magic)
            elif pos.get("magic", pos.get("magic_number")) is not None:
                action["magic"] = int(pos.get("magic",
                                              pos.get("magic_number")))
            actions.append(action)
        return actions

    # Alias matching the BaseStrategy.on_tick signature.
    def on_tick(self, tick: dict, open_positions: list,
                atr_value: Optional[float] = None,
                magic: Optional[int] = None) -> List[dict]:
        return self.trail_positions(tick, open_positions,
                                    atr_value=atr_value, magic=magic)


# ---------------------------------------------------------------------------
# Wrapper strategy
# ---------------------------------------------------------------------------

class AtrTrailingWrapper(BaseStrategy):
    """BaseStrategy wrapper adding ATR trailing stops to another strategy.

    Usage:
        inner = EmaAtrTrend(magic_number=51002, params={...})
        strat = AtrTrailingWrapper(magic_number=51002, inner_strategy=inner,
                                   params={"atr_multiplier": 2.0})

    Or standalone (no inner): emits no entries and trails only positions
    carrying the wrapper's own magic. Use AtrTrailingStop directly when a
    strategy-agnostic trailing component is needed.
    """

    name = "atr_trailing"
    description = ("ATR trailing-stop wrapper: delegates entries to a "
                   "wrapped strategy and trails open stops by "
                   "atr_multiplier x ATR on every tick.")
    default_params: Dict[str, Any] = {
        "atr_period": 14,
        "atr_multiplier": 2.0,
        "trail_mult": 2.0,          # alias of atr_multiplier
        "activation_atr_mult": 0.0,
        "min_step": 0.10,
        "use_breakeven": False,
        "breakeven_trigger_atr": 1.0,
        "breakeven_offset": 0.0,
        "default_atr": None,
    }

    def __init__(self, magic_number: int, symbol: str = "XAUUSD",
                 params: Optional[dict] = None,
                 inner_strategy: Optional[BaseStrategy] = None,
                 inner: Optional[BaseStrategy] = None):
        provided: Dict[str, Any] = dict(params or {})
        inner_obj = inner_strategy if inner_strategy is not None else inner
        if inner_obj is None and isinstance(provided.get("inner_strategy"),
                                           BaseStrategy):
            inner_obj = provided.pop("inner_strategy")
        super().__init__(magic_number, symbol=symbol, params=provided)
        self.inner_strategy: Optional[BaseStrategy] = inner_obj
        self.inner = self.inner_strategy  # convenience alias

        # Accept registry and legacy aliases, but store one effective value
        # so parameter mining cannot silently vary an unused field.
        mult = provided.get("atr_multiplier")
        alias = provided.get("atr_mult", provided.get("trail_mult"))
        default_mult = self.default_params["atr_multiplier"]
        if mult is None or (alias is not None
                            and float(mult) == float(default_mult)):
            mult = alias if alias is not None else default_mult
        mult = float(mult)
        self.params["atr_multiplier"] = mult
        self.trailing = AtrTrailingStop(
            atr_period=int(self.get_param("atr_period", 14)),
            atr_multiplier=float(mult),
            activation_atr_mult=float(
                self.get_param("activation_atr_mult", 0.0)),
            min_step=float(self.get_param("min_step", 0.10)),
            use_breakeven=bool(self.get_param("use_breakeven", False)),
            breakeven_trigger_atr=float(
                self.get_param("breakeven_trigger_atr", 1.0)),
            breakeven_offset=float(self.get_param("breakeven_offset", 0.0)),
        )
        self._last_atr: Optional[float] = None
        self._last_close: Optional[float] = None

    # -- ATR cache -----------------------------------------------------------
    def update_atr(self, df: pd.DataFrame) -> Optional[float]:
        """Recompute and cache the latest ATR from bars; returns it."""
        value = self.trailing.atr_value(df)
        if value is not None:
            self._last_atr = value
        if df is not None and len(df) and "close" in df.columns:
            self._last_close = _as_float(df["close"].iloc[-1])
        return self._last_atr

    def set_atr(self, value: Optional[float]) -> None:
        self._last_atr = _as_float(value)

    @property
    def last_atr(self) -> Optional[float]:
        return self._last_atr

    # -- entries: delegate to the wrapped strategy ------------------------------
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is not None and len(df):
            self.update_atr(df)
        if self.inner_strategy is not None:
            out = self.inner_strategy.generate_signals(df)
            # Re-cache ATR from the frame actually traded on.
            if out is not None and len(out):
                self.update_atr(out)
            return out
        # No inner strategy: component-only mode, no entry signals.
        return self.generate_signals_no_inner(df)

    def generate_signals_no_inner(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or len(df) == 0:
            return super().generate_signals(df)
        return self.finalize_signals(self.empty_signals(df))

    # -- trailing on tick ---------------------------------------------------------
    def _target_magic(self) -> int:
        return self.magic_number

    def on_tick(self, tick: dict, open_positions: list) -> List[dict]:
        tick = tick or {}
        atr_value = _first_float(tick, ("atr", "atr_value"))
        if atr_value is None:
            bars = tick.get("bars", tick.get("df"))
            if isinstance(bars, pd.DataFrame):
                atr_value = self.update_atr(bars)
        if atr_value is None:
            atr_value = self._last_atr
        if atr_value is None:
            atr_value = _as_float(self.get_param("default_atr"))
        if atr_value is None:
            # Let the wrapped strategy trail first if it has its own logic,
            # otherwise stay silent rather than guessing a stop distance.
            if self.inner_strategy is not None:
                try:
                    return self.inner_strategy.on_tick(
                        tick, self.own_positions(open_positions))
                except Exception:
                    return []
            return []

        actions = self.trailing.trail_positions(
            tick, self.own_positions(open_positions), atr_value=atr_value,
            magic=self._target_magic())
        # Ensure every action is stamped with this strategy's own magic.
        for a in actions:
            a.setdefault("magic", self._target_magic())
        return actions


# Registry-friendly alias: usable directly as a (component-only) strategy.
AtrTrailingStrategy = AtrTrailingWrapper
