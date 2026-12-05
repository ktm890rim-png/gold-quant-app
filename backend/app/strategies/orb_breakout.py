"""
Opening Range Breakout (ORB) strategy for XAUUSD.

Logic
-----
For each trading day / session:
  1. The opening range is formed during ``[session_start, session_start +
     range_minutes)``. Its high / low define the range.
  2. After the range window ends, a close above the range high (+ buffer)
     is a long breakout (signal = 1); a close below the range low
     (- buffer) is a short breakout (signal = -1).
  3. Only the first breakout per session is taken by default
     (``one_trade_per_session=True``), so the strategy does not whipsaw
     in and out of the same range all day.
  4. Stop-loss / take-profit are either ATR-based or range-based
     (configurable via ``sl_mode`` / ``tp_mode``).

Every signal bar always carries a hard SL (the risk manager and the
order executor reject orders without one anyway).

Contract (shared by all strategies in this project):
  * ``__init__(magic_number: int, symbol='XAUUSD', params: dict = None)``
  * ``generate_signals(df)`` -> COPY of df with columns
    ``signal`` (1 / -1 / 0), ``sl_price``, ``tp_price``.
    Input df columns: time, open, high, low, close, volume.
  * ``on_tick(tick: dict, open_positions: list)`` -> list of
    stop-modify action dicts.

Only pandas / numpy / stdlib are used.
"""

from __future__ import annotations

from datetime import time as dtime, timedelta
from typing import Any

import numpy as np
import pandas as pd

try:  # BaseStrategy lives in the same package once package #7 lands.
    from .base import BaseStrategy
except Exception:  # pragma: no cover - standalone fallback
    try:
        from backend.app.strategies.base import BaseStrategy  # type: ignore
    except Exception:

        class BaseStrategy:  # type: ignore[no-redef]
            """Minimal fallback mirroring the shared contract."""

            def __init__(
                self,
                magic_number: int,
                symbol: str = "XAUUSD",
                params: dict | None = None,
            ):
                self.magic_number = int(magic_number)
                self.magic = int(magic_number)
                self.symbol = symbol
                self.params = dict(params or {})

            def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
                raise NotImplementedError

            def on_tick(self, tick: dict, open_positions: list) -> list:
                return []


DEFAULT_PARAMS: dict[str, Any] = {
    # --- session / range definition -------------------------------------
    # "HH:MM" in the timezone of the df `time` column (broker/server time
    # as supplied by the gateway). Overrides hour/minute below if set.
    "session_start": "08:00",
    "session_start_hour": 8,
    "session_start_minute": 0,
    "range_minutes": 30,
    # Optional session end "HH:MM"; breakouts after it are ignored.
    # None = no end filter (signals allowed until the next session).
    "session_end": None,
    # --- breakout --------------------------------------------------------
    "buffer_price": 0.0,          # absolute buffer beyond range edge
    "buffer_atr_mult": 0.0,       # buffer as fraction of ATR (added to above)
    "allow_long": True,
    "allow_short": True,
    "one_trade_per_session": True,
    "require_close_breakout": True,  # True: close crosses; False: high/low pokes
    # Skip sessions whose range is degenerate / absurd (0 disables a filter).
    "min_range_price": 0.0,
    "max_range_price": 0.0,
    # --- ATR -------------------------------------------------------------
    "atr_period": 14,
    # --- SL / TP ----------------------------------------------------------
    # sl_mode / tp_mode: "atr" | "range" | "rr"
    #   atr   -> distance = ATR * mult
    #   range -> distance = range_height * mult (SL for "range" long is the
    #            opposite range edge when range_sl_mult == 1.0)
    #   rr    -> TP only: distance = SL distance * rr_ratio
    "sl_mode": "atr",
    "tp_mode": "rr",
    "atr_sl_mult": 1.5,
    "atr_tp_mult": 3.0,
    "range_sl_mult": 1.0,
    "range_tp_mult": 2.0,
    "rr_ratio": 2.0,
    # Fallback SL/TP distance (price units) when neither ATR nor range
    # height is available (e.g. very first bars).
    "fallback_sl_price": 3.0,
    "fallback_tp_price": 6.0,
    # --- on_tick trailing / breakeven ------------------------------------
    "trailing_enabled": True,
    "breakeven_trigger_price": 3.0,   # profit (price) before SL -> breakeven
    "breakeven_offset_price": 0.10,   # lock a little profit at breakeven
    "trailing_distance_price": 2.5,   # keep SL this far behind best price
    "trailing_atr_mult": 0.0,         # if >0 and tick carries atr, use atr*mult
}


def _parse_hhmm(value: Any, fallback_hour: int, fallback_minute: int) -> dtime:
    if isinstance(value, str) and ":" in value:
        try:
            hh, mm = value.strip().split(":", 1)
            return dtime(hour=int(hh) % 24, minute=int(mm) % 60)
        except Exception:
            pass
    if isinstance(value, dtime):
        return value
    return dtime(hour=int(fallback_hour) % 24, minute=int(fallback_minute) % 60)


def _compute_atr(df: pd.DataFrame, period: int) -> pd.Series:
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    period = max(int(period), 1)
    atr = tr.rolling(window=period, min_periods=1).mean()
    # Wilder smoothing flavour is also fine; rolling mean keeps it simple
    # and deterministic for tests/backtests.
    return atr


class ORBBreakoutStrategy(BaseStrategy):
    """Opening Range Breakout strategy."""

    name = "ORB Breakout"
    default_params = DEFAULT_PARAMS

    def __init__(
        self,
        magic_number: int = 51001,
        symbol: str = "XAUUSD",
        params: dict | None = None,
    ):
        merged: dict[str, Any] = dict(DEFAULT_PARAMS)
        if params:
            merged.update(params)
        # BaseStrategy signature: (magic_number, symbol, params)
        try:
            super().__init__(magic_number, symbol=symbol, params=merged)
        except TypeError:
            super().__init__(magic_number, symbol, merged)  # type: ignore[misc]
        self.magic_number = int(magic_number)
        self.magic = int(magic_number)
        self.symbol = symbol
        self.params = merged

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _session_start_time(self) -> dtime:
        p = self.params
        return _parse_hhmm(
            p.get("session_start"),
            int(p.get("session_start_hour", 8)),
            int(p.get("session_start_minute", 0)),
        )

    def _session_end_time(self) -> dtime | None:
        raw = self.params.get("session_end")
        if raw is None or raw == "":
            return None
        return _parse_hhmm(raw, 23, 59)

    def _sl_tp(
        self,
        direction: int,
        entry: float,
        atr_value: float,
        range_high: float,
        range_low: float,
    ) -> tuple[float, float]:
        p = self.params
        range_height = float(range_high - range_low) if np.isfinite(range_high) and np.isfinite(range_low) else float("nan")

        # ---- SL distance / price ----
        sl_mode = str(p.get("sl_mode", "atr")).lower()
        if sl_mode == "range" and np.isfinite(range_height) and range_height > 0:
            if direction > 0:
                sl_price = float(range_high - range_height * float(p["range_sl_mult"]))
            else:
                sl_price = float(range_low + range_height * float(p["range_sl_mult"]))
            sl_dist = abs(entry - sl_price)
        elif np.isfinite(atr_value) and atr_value > 0:
            sl_dist = float(atr_value * float(p["atr_sl_mult"]))
            sl_price = entry - sl_dist if direction > 0 else entry + sl_dist
        elif np.isfinite(range_height) and range_height > 0:
            sl_dist = float(range_height * float(p["range_sl_mult"]))
            sl_price = entry - sl_dist if direction > 0 else entry + sl_dist
        else:
            sl_dist = float(p["fallback_sl_price"])
            sl_price = entry - sl_dist if direction > 0 else entry + sl_dist

        if sl_dist <= 0:  # degenerate range edge == entry; fall back
            sl_dist = float(p["fallback_sl_price"])
            sl_price = entry - sl_dist if direction > 0 else entry + sl_dist

        # ---- TP distance / price ----
        tp_mode = str(p.get("tp_mode", "rr")).lower()
        if tp_mode == "range" and np.isfinite(range_height) and range_height > 0:
            tp_dist = float(range_height * float(p["range_tp_mult"]))
        elif tp_mode == "atr" and np.isfinite(atr_value) and atr_value > 0:
            tp_dist = float(atr_value * float(p["atr_tp_mult"]))
        elif tp_mode == "rr":
            tp_dist = float(sl_dist * float(p["rr_ratio"]))
        elif np.isfinite(atr_value) and atr_value > 0:
            tp_dist = float(atr_value * float(p["atr_tp_mult"]))
        elif np.isfinite(range_height) and range_height > 0:
            tp_dist = float(range_height * float(p["range_tp_mult"]))
        else:
            tp_dist = float(p["fallback_tp_price"])

        if tp_dist <= 0:
            tp_dist = float(p["fallback_tp_price"])
        tp_price = entry + tp_dist if direction > 0 else entry - tp_dist
        return float(sl_price), float(tp_price)

    # ------------------------------------------------------------------
    # signals
    # ------------------------------------------------------------------
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None:
            return super().generate_signals(df)
        out = df.copy()
        out["signal"] = 0
        out["sl_price"] = np.nan
        out["tp_price"] = np.nan

        if len(out) == 0:
            return self.finalize_signals(out)
        required = {"time", "open", "high", "low", "close"}
        if not required.issubset(set(out.columns)):
            return self.finalize_signals(out)

        p = self.params
        work = out.copy()
        times = pd.to_datetime(work["time"], errors="coerce")
        # If time parsing failed entirely, fall back to positional bars:
        # treat the first `range_bars` bars of each 288-bar (M5 day) block
        # as the range. In practice gateway data always has real times.
        if times.isna().all():
            return self.finalize_signals(self._signals_positional(work, out))

        work["_dt"] = times
        work = work.sort_values("_dt").reset_index(drop=False)
        # Map sorted rows back to original positions via stored index.
        orig_index = work["index"].to_numpy() if "index" in work.columns else work.index.to_numpy()

        atr = _compute_atr(work, int(p.get("atr_period", 14)))
        work["_atr"] = atr.to_numpy()

        start_t = self._session_start_time()
        end_t = self._session_end_time()
        range_delta = timedelta(minutes=int(p.get("range_minutes", 30)))

        signals = np.zeros(len(work), dtype=int)
        sls = np.full(len(work), np.nan, dtype=float)
        tps = np.full(len(work), np.nan, dtype=float)

        # Precompute per-session (calendar date of session start) ranges.
        # A bar belongs to the session that starts on its own date if its
        # clock time is >= session start; early-morning bars before the
        # start belong to the previous date's session (already closed for
        # new entries in practice because the range is long finished, but
        # grouping this way keeps the range lookup correct).
        dates = work["_dt"].dt.date.to_numpy()
        clocks = work["_dt"].dt.time.to_numpy()
        session_keys: list[Any] = []
        for d, c in zip(dates, clocks):
            if c >= start_t:
                session_keys.append(d)
            else:
                session_keys.append(d - timedelta(days=1))
        work["_session"] = session_keys

        highs = work["high"].astype(float).to_numpy()
        lows = work["low"].astype(float).to_numpy()
        closes = work["close"].astype(float).to_numpy()
        atrs = work["_atr"].to_numpy(dtype=float)

        traded_sessions: set[Any] = set()

        # Build range per session from bars inside the window.
        range_by_session: dict[Any, tuple[float, float, Any]] = {}
        for i in range(len(work)):
            dt_i = work["_dt"].iloc[i]
            sess = session_keys[i]
            # Reconstruct this session's start datetime.
            from datetime import datetime as _dt_cls

            sess_start = _dt_cls.combine(sess, start_t)
            # pd.Timestamp comparison handles tz-naive data from the gateway.
            try:
                in_window = (dt_i >= pd.Timestamp(sess_start)) and (
                    dt_i < pd.Timestamp(sess_start + range_delta)
                )
            except Exception:
                in_window = False
            if in_window:
                if sess in range_by_session:
                    rh, rl, _ = range_by_session[sess]
                    range_by_session[sess] = (
                        max(rh, float(highs[i])),
                        min(rl, float(lows[i])),
                        sess_start,
                    )
                else:
                    range_by_session[sess] = (float(highs[i]), float(lows[i]), sess_start)

        one_per = bool(p.get("one_trade_per_session", True))
        allow_long = bool(p.get("allow_long", True))
        allow_short = bool(p.get("allow_short", True))
        require_close = bool(p.get("require_close_breakout", True))
        min_range = float(p.get("min_range_price", 0.0) or 0.0)
        max_range = float(p.get("max_range_price", 0.0) or 0.0)
        buffer_price = float(p.get("buffer_price", 0.0) or 0.0)
        buffer_atr_mult = float(p.get("buffer_atr_mult", 0.0) or 0.0)

        prev_close: float | None = None
        prev_session: Any = None

        for i in range(len(work)):
            sess = session_keys[i]
            if sess != prev_session:
                prev_close = None
                prev_session = sess

            info = range_by_session.get(sess)
            if info is None:
                prev_close = float(closes[i])
                continue
            range_high, range_low, sess_start = info
            range_height = range_high - range_low

            dt_i = work["_dt"].iloc[i]
            range_end = pd.Timestamp(sess_start + range_delta)
            # Still inside the opening range -> no signals.
            if dt_i < range_end:
                prev_close = float(closes[i])
                continue
            # Optional session-end filter.
            if end_t is not None and clocks[i] > end_t and clocks[i] >= start_t:
                prev_close = float(closes[i])
                continue
            # Range sanity filters.
            if range_height <= 0:
                prev_close = float(closes[i])
                continue
            if min_range > 0 and range_height < min_range:
                prev_close = float(closes[i])
                continue
            if max_range > 0 and range_height > max_range:
                prev_close = float(closes[i])
                continue
            if one_per and sess in traded_sessions:
                prev_close = float(closes[i])
                continue

            atr_i = float(atrs[i]) if np.isfinite(atrs[i]) else float("nan")
            buffer = buffer_price + (
                buffer_atr_mult * atr_i if np.isfinite(atr_i) else 0.0
            )
            upper = range_high + buffer
            lower = range_low - buffer

            direction = 0
            entry = float(closes[i])
            if require_close:
                if allow_long and entry > upper:
                    # Cross semantics when not one-per-session; with
                    # one-per-session the first close beyond the edge is
                    # exactly the cross bar anyway.
                    if one_per or prev_close is None or prev_close <= upper:
                        direction = 1
                if direction == 0 and allow_short and entry < lower:
                    if one_per or prev_close is None or prev_close >= lower:
                        direction = -1
            else:
                if allow_long and float(highs[i]) > upper:
                    direction = 1
                    entry = float(closes[i])
                elif allow_short and float(lows[i]) < lower:
                    direction = -1
                    entry = float(closes[i])

            if direction != 0:
                sl_price, tp_price = self._sl_tp(
                    direction, entry, atr_i, range_high, range_low
                )
                # Hard-SL invariant: SL must sit on the correct side.
                if direction > 0 and not sl_price < entry:
                    sl_price = entry - float(p["fallback_sl_price"])
                if direction < 0 and not sl_price > entry:
                    sl_price = entry + float(p["fallback_sl_price"])
                if direction > 0 and not tp_price > entry:
                    tp_price = entry + float(p["fallback_tp_price"])
                if direction < 0 and not tp_price < entry:
                    tp_price = entry - float(p["fallback_tp_price"])
                signals[i] = direction
                sls[i] = sl_price
                tps[i] = tp_price
                if one_per:
                    traded_sessions.add(sess)

            prev_close = float(closes[i])

        # Scatter sorted results back onto the original frame order.
        sig_series = pd.Series(signals, index=orig_index)
        sl_series = pd.Series(sls, index=orig_index)
        tp_series = pd.Series(tps, index=orig_index)
        out["signal"] = sig_series.reindex(out.index).fillna(0).astype(int).to_numpy()
        out["sl_price"] = sl_series.reindex(out.index).to_numpy()
        out["tp_price"] = tp_series.reindex(out.index).to_numpy()
        return self.finalize_signals(out)

    def _signals_positional(self, work: pd.DataFrame, out: pd.DataFrame) -> pd.DataFrame:
        """Fallback when `time` is unparseable: first N bars = range.

        range_bars is derived from range_minutes assuming M5 bars
        (5 minutes each) unless `range_bars` is passed explicitly.
        """
        p = self.params
        range_bars = int(p.get("range_bars", max(int(p.get("range_minutes", 30)) // 5, 1)))
        if len(work) <= range_bars:
            return out
        range_high = float(work["high"].iloc[:range_bars].max())
        range_low = float(work["low"].iloc[:range_bars].min())
        atr = _compute_atr(work, int(p.get("atr_period", 14)))
        for i in range(range_bars, len(work)):
            close = float(work["close"].iloc[i])
            direction = 0
            if bool(p.get("allow_long", True)) and close > range_high:
                direction = 1
            elif bool(p.get("allow_short", True)) and close < range_low:
                direction = -1
            if direction:
                sl_price, tp_price = self._sl_tp(
                    direction, close, float(atr.iloc[i]), range_high, range_low
                )
                out.iloc[i, out.columns.get_loc("signal")] = direction
                out.iloc[i, out.columns.get_loc("sl_price")] = sl_price
                out.iloc[i, out.columns.get_loc("tp_price")] = tp_price
                if bool(p.get("one_trade_per_session", True)):
                    break
        out["signal"] = out["signal"].astype(int)
        return out

    # ------------------------------------------------------------------
    # tick-level position management: breakeven + trailing stop
    # ------------------------------------------------------------------
    def on_tick(self, tick: dict, open_positions: list) -> list:
        if not self.params.get("trailing_enabled", True):
            return []
        if not tick or not open_positions:
            return []

        def finite_positive(value):
            try:
                result = float(value)
            except (TypeError, ValueError, OverflowError):
                return None
            return result if np.isfinite(result) and result > 0 else None

        bid = finite_positive(tick.get("bid", tick.get("price", tick.get("close"))))
        ask = finite_positive(tick.get("ask", tick.get("price", tick.get("close"))))
        if bid is None and ask is None:
            return []
        bid_f = bid if bid is not None else ask
        ask_f = ask if ask is not None else bid
        atr_f = finite_positive(tick.get("atr"))

        p = self.params
        be_trigger = float(p.get("breakeven_trigger_price", 3.0))
        be_offset = float(p.get("breakeven_offset_price", 0.10))
        trail_dist = float(p.get("trailing_distance_price", 2.5))
        trail_atr_mult = float(p.get("trailing_atr_mult", 0.0) or 0.0)
        if trail_atr_mult > 0 and np.isfinite(atr_f) and atr_f > 0:
            trail_dist = float(atr_f * trail_atr_mult)

        actions: list[dict[str, Any]] = []
        for pos in self.own_positions(open_positions):
            pos_symbol = pos.get("symbol")
            if pos_symbol is not None and str(pos_symbol) != self.symbol:
                continue

            ticket = pos.get("ticket", pos.get("id", pos.get("position_id")))
            direction = 0
            for key in ("direction", "side", "action"):
                raw = pos.get(key)
                if isinstance(raw, str):
                    side = raw.strip().lower()
                    if side in ("buy", "long", "bid", "1", "+1"):
                        direction = 1
                        break
                    if side in ("sell", "short", "ask", "-1"):
                        direction = -1
                        break
                elif raw is not None:
                    try:
                        numeric = float(raw)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if np.isfinite(numeric) and numeric != 0:
                        direction = 1 if numeric > 0 else -1
                        break
            if direction == 0:
                raw_type = pos.get("type", pos.get("position_type"))
                if isinstance(raw_type, str):
                    side = raw_type.strip().lower()
                    if side in ("buy", "long", "bid", "0"):
                        direction = 1
                    elif side in ("sell", "short", "ask", "1"):
                        direction = -1
                elif raw_type is not None:
                    try:
                        type_value = int(raw_type)
                        if type_value == 0:
                            direction = 1
                        elif type_value == 1:
                            direction = -1
                    except (TypeError, ValueError, OverflowError):
                        pass
            if direction == 0:
                continue

            entry_f = finite_positive(pos.get("open_price", pos.get("entry_price", pos.get("price_open"))))
            if entry_f is None:
                continue
            cur_sl_f = finite_positive(pos.get("sl_price", pos.get("sl", pos.get("stop_loss"))))
            cur_tp_f = finite_positive(pos.get("tp_price", pos.get("tp", pos.get("take_profit"))))

            new_sl: float | None = None
            reason = ""
            if direction > 0:
                profit = bid_f - entry_f
                if profit >= be_trigger:
                    candidate = max(entry_f + be_offset, bid_f - trail_dist)
                    if candidate < bid_f and (cur_sl_f is None or candidate > cur_sl_f):
                        new_sl = float(candidate)
                        reason = "orb_trailing" if bid_f - trail_dist >= entry_f + be_offset else "orb_breakeven"
            else:
                profit = entry_f - ask_f
                if profit >= be_trigger:
                    candidate = min(entry_f - be_offset, ask_f + trail_dist)
                    if candidate > ask_f and (cur_sl_f is None or candidate < cur_sl_f):
                        new_sl = float(candidate)
                        reason = "orb_trailing" if ask_f + trail_dist <= entry_f - be_offset else "orb_breakeven"

            if new_sl is not None and new_sl > 0:
                actions.append(
                    {
                        "action": "modify_sl",
                        "type": "modify_sl",
                        "ticket": ticket,
                        "position_id": ticket,
                        "symbol": self.symbol,
                        "magic": self.magic_number,
                        "new_sl": float(new_sl),
                        "new_tp": cur_tp_f,
                        "sl_price": float(new_sl),
                        "tp_price": cur_tp_f,
                        "reason": reason,
                    }
                )
        return actions


# Aliases (registry / tests may use either spelling)
OrbBreakoutStrategy = ORBBreakoutStrategy
ORBStrategy = ORBBreakoutStrategy

__all__ = [
    "ORBBreakoutStrategy",
    "OrbBreakoutStrategy",
    "ORBStrategy",
    "DEFAULT_PARAMS",
]
