"""AutoTrader — the fully automatic trading loop (package #5).

Pipeline on every CLOSED bar, with no manual step inside the loop:

    closed bar df
      -> each enabled strategy.generate_signals(df)
      -> act ONLY on the last bar's signal
      -> skip when that strategy (magic) already holds a position
         in the same symbol (magic isolation / no duplicate entries)
      -> RiskManager.check_order (hard SL mandatory, lot cap,
         daily-loss halt, position/lot limits, spread policy)
      -> executor(action, lot, sl_price, tp_price, magic)
      -> record the action

Position management runs per tick:

    manage_positions(tick, open_positions)
      -> each strategy.on_tick(tick, open_positions)
      -> trailing / break-even stop-modify actions are forwarded to
         the executor when it supports modification, and returned.

Safety:
* Default lot 0.01; the RiskManager enforces the 0.03 hard cap and
  rejects any order without a hard stop-loss.
* When the risk manager is halted (daily loss / panic) or the
  scheduler is paused/panicked, on_closed_bar places nothing.
* The executor is injected (callable or object), so tests drive this
  class with a fake executor and no MT5 terminal is required.
* Live sending is the executor's gate (GOLDQUANT_LIVE=1 + app master
  switch); AutoTrader itself never imports MT5.

Strategies dict accepted forms (values):
* a BaseStrategy instance (magic read from ``magic_number``), or
* a registry entry dict {cls, magic, default_params, ...} which is
  instantiated here, or
* keyed directly by magic number.
"""

from __future__ import annotations

import inspect
import math
from typing import Any, Callable, Dict, Iterable, List, Optional

try:  # scheduler lives in the same package; guard for isolated loading
    from .scheduler import StrategyScheduler
except Exception:  # pragma: no cover
    try:
        from scheduler import StrategyScheduler  # type: ignore
    except Exception:
        StrategyScheduler = None  # type: ignore


# ---------------------------------------------------------------------------
# Package #64: semi-auto pending queue attachment.
#
# In trading mode "semi" (see core/trading_mode.py), signals are not
# executed; they are enqueued here for the user's explicit approval.
# The queue is attached by app wiring via set_pending_queue(); when no
# queue is attached, semi-mode signals are skipped with a note.
# ---------------------------------------------------------------------------

_PENDING_QUEUE: Any = None


def set_pending_queue(queue: Any) -> None:
    """Attach (or detach, with None) the semi-auto PendingQueue."""
    global _PENDING_QUEUE
    _PENDING_QUEUE = queue


def get_pending_queue() -> Any:
    return _PENDING_QUEUE


def _is_nan(value: Any) -> bool:
    if value is None:
        return True
    try:
        return math.isnan(float(value))
    except (TypeError, ValueError):
        return False


def _f(value: Any) -> Optional[float]:
    if _is_nan(value):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


class AutoTrader:
    """Closed-bar signal -> risk -> execution loop, fully automatic."""

    def __init__(self, strategies: dict, risk: Any, executor: Any,
                 lot: float = 0.01, scheduler: Any = None,
                 symbol: str = "XAUUSD") -> None:
        self.risk = risk
        self.executor = executor
        self.lot = float(lot)
        self.symbol = symbol
        if scheduler is not None:
            self.scheduler = scheduler
            # Make sure every passed strategy is known to the scheduler.
            for key, value in (strategies or {}).items():
                magic = self._magic_of(key, value)
                if magic is not None and self.scheduler.get(magic) is None:
                    self.scheduler.register(key, value)
        elif StrategyScheduler is not None:
            self.scheduler = StrategyScheduler(strategies or {}, risk=risk)
        else:  # pragma: no cover - scheduler module unavailable
            self.scheduler = None
            self._fallback_strategies = self._normalize(strategies or {})
        self.history: List[dict] = []          # executed + managed actions
        self.rejections: List[dict] = []       # risk/duplicate rejections
        self._open_positions: List[dict] = []  # last known open positions

    # ------------------------------------------------------------------
    # Strategy bookkeeping
    # ------------------------------------------------------------------
    @staticmethod
    def _magic_of(key: Any, value: Any) -> Optional[int]:
        if isinstance(value, dict):
            magic = value.get("magic")
            if magic is not None:
                return int(magic)
        magic = getattr(value, "magic_number", None)
        if magic is not None:
            return int(magic)
        try:
            return int(key)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _normalize(strategies: Dict[Any, Any]) -> Dict[int, Any]:
        out: Dict[int, Any] = {}
        for key, value in strategies.items():
            magic = AutoTrader._magic_of(key, value)
            if magic is None:
                continue
            if isinstance(value, dict) and "cls" in value:
                cls = value["cls"]
                value = cls(magic_number=magic,
                            symbol=value.get("symbol", "XAUUSD"),
                            params=dict(value.get("default_params") or {}))
            out[magic] = value
        return out

    def _strategies(self) -> Dict[int, Any]:
        if self.scheduler is not None:
            return self.scheduler.all_strategies()
        return dict(self._fallback_strategies)

    def _enabled_strategies(self) -> Dict[int, Any]:
        if self.scheduler is not None:
            return self.scheduler.enabled_strategies()
        return self._strategies()

    # Enable/disable + master switch passthroughs ----------------------
    def enable_strategy(self, magic: int) -> bool:
        return bool(self.scheduler and self.scheduler.enable(magic))

    def disable_strategy(self, magic: int) -> bool:
        return bool(self.scheduler and self.scheduler.disable(magic))

    def start(self) -> bool:
        return bool(self.scheduler and self.scheduler.start())

    def pause(self) -> None:
        if self.scheduler is not None:
            self.scheduler.pause()

    # ------------------------------------------------------------------
    # Open-position state
    # ------------------------------------------------------------------
    def update_open_positions(self, open_positions: Iterable[dict]) -> None:
        self._open_positions = [dict(p) for p in open_positions or []]

    def _current_open_positions(self) -> List[dict]:
        """Best available view of open positions.

        Prefers a live query on the executor (get_open_positions /
        fetch_positions / open_positions attribute) and falls back to
        the internally tracked list.
        """
        ex = self.executor
        for attr in ("get_open_positions", "fetch_positions", "get_positions"):
            fn = getattr(ex, attr, None)
            if callable(fn):
                try:
                    positions = fn()
                except Exception:
                    positions = None
                if positions is not None:
                    return [dict(p) for p in positions]
        attr_positions = getattr(ex, "open_positions", None)
        if isinstance(attr_positions, list):
            return [dict(p) for p in attr_positions]
        return list(self._open_positions)

    @staticmethod
    def _has_position(open_positions: List[dict], magic: int,
                      symbol: str) -> bool:
        for pos in open_positions:
            if pos.get("magic") is None:
                continue
            try:
                pos_magic = int(pos.get("magic"))
            except (TypeError, ValueError):
                continue
            if pos_magic == int(magic) and \
                    pos.get("symbol", symbol) == symbol:
                return True
        return False

    def _lot_hint_for_signal(self, row: Any) -> Optional[float]:
        if not hasattr(row, "get"):
            return None
        requested = _f(row.get("requested_lot"))
        return requested if requested is not None else _f(row.get("intended_lot"))

    def _lot_for_signal(self, row: Any, has_requested_lot: bool = True) -> float:
        """Resolve a strategy sizing hint without weakening risk gates."""
        requested = self._lot_hint_for_signal(row) if has_requested_lot else None
        if requested is None:
            requested = self.lot
        cap = 0.03
        config = getattr(self.risk, "config", None)
        for name in ("hard_max_lot", "max_total_lot"):
            configured = _f(getattr(config, name, None)) if config is not None else None
            if configured is not None and configured > 0:
                cap = min(cap, configured)
        if cap < 0.01:
            return 0.0
        return min(cap, max(0.01, requested))

    @staticmethod
    def _supports_keyword(fn: Any, name: str) -> bool:
        try:
            parameters = inspect.signature(fn).parameters.values()
        except (TypeError, ValueError):
            return False
        return any(parameter.name == name or
                   parameter.kind == inspect.Parameter.VAR_KEYWORD
                   for parameter in parameters)

    # ------------------------------------------------------------------
    # Executor dispatch
    # ------------------------------------------------------------------
    def _send_order(self, action: str, lot: float, sl_price: Optional[float],
                    tp_price: Optional[float], magic: int) -> Any:
        """Call the injected executor using its supported interface."""
        ex = self.executor
        send = getattr(ex, "send_market_order", None)
        if callable(send):
            return send(action, lot, sl_price, tp_price, magic)
        execute = getattr(ex, "execute", None)
        if callable(execute):
            return execute(action, lot, sl_price, tp_price, magic)
        if callable(ex):
            return ex(action, lot, sl_price, tp_price, magic)
        raise TypeError("executor is not callable and exposes no "
                        "send_market_order/execute method")

    def _forward_modify(self, action: dict) -> Any:
        """Forward a stop-modify action to the executor when supported."""
        ex = self.executor
        for attr in ("modify_position", "apply_action", "modify"):
            fn = getattr(ex, attr, None)
            if callable(fn):
                try:
                    return fn(action)
                except TypeError:
                    return fn(action.get("ticket"), action.get("sl_price"))
        return None

    # ------------------------------------------------------------------
    # Gate checks
    # ------------------------------------------------------------------
    def _blocked_reason(self) -> Optional[str]:
        if self.scheduler is not None:
            if getattr(self.scheduler, "panicked", False):
                return "scheduler panicked"
            if not getattr(self.scheduler, "running", True):
                return "scheduler paused"
        if self.risk is not None and getattr(self.risk, "halted", False):
            return "risk manager halted"
        return None

    def _trading_mode_gate(self, action: str, symbol: str,
                           sl_price: Optional[float],
                           tp_price: Optional[float], magic: int,
                           price: Optional[float],
                           bar_time: Any, lot: Optional[float] = None) -> Optional[dict]:
        """Package #64 trading-mode gate, consulted lazily per signal.

        Returns None when the signal may execute now (mode ``auto``).
        An unavailable/invalid mode blocks execution. Returns a
        note dict when the signal must NOT execute now:

        * mode ``manual``: notify-only — the note is recorded in the
          on_closed_bar result and nothing is sent;
        * mode ``semi``: the signal is enqueued into the attached
          PendingQueue (module-level, see set_pending_queue) for the
          user's approval; with no queue attached the signal is
          skipped with a note.
        """
        try:
            try:
                from . import trading_mode as _tm
            except Exception:
                import trading_mode as _tm  # type: ignore
            mode = _tm.get_mode()
        except Exception:
            mode = "unavailable"
        if mode == "auto":
            return None
        note = {
            "side": action,
            "symbol": symbol,
            "lot": self.lot if lot is None else lot,
            "sl_price": sl_price,
            "tp_price": tp_price,
            "magic": magic,
            "price": price,
            "time": str(bar_time) if bar_time is not None else None,
        }
        if mode == "manual":
            return {
                "action": "manual_mode_signal",
                "status": "notify_only",
                "reason": "trading mode = manual: signal recorded, "
                          "not executed",
                **note,
            }
        if mode == "semi":
            queue = _PENDING_QUEUE
            if queue is not None:
                try:
                    pending_id = queue.enqueue(
                        {**note, "action": action, "source": "auto_trader"})
                    return {
                        "action": "semi_pending_signal",
                        "status": "queued",
                        "pending_id": pending_id,
                        "reason": "trading mode = semi: signal queued "
                                  "for user confirmation",
                        **note,
                    }
                except Exception:
                    pass  # fall through to the skip note below
            return {
                "action": "semi_pending_signal",
                "status": "skipped_no_queue",
                "reason": "trading mode = semi but no pending queue "
                          "attached; signal skipped",
                **note,
            }
        return {"action": "mode_unavailable", "status": "rejected",
                "reason": "trading mode unavailable or invalid", **note}

    # ------------------------------------------------------------------
    # Main loop: closed bar -> signals -> risk -> executor
    # ------------------------------------------------------------------
    def on_closed_bar(self, df: Any,
                      open_positions: Optional[Iterable[dict]] = None
                      ) -> List[dict]:
        """Process one newly closed bar set; return executed actions."""
        if df is None or len(df) == 0:
            return []
        if open_positions is not None:
            self.update_open_positions(open_positions)
        if self._blocked_reason() is not None:
            return []

        # An explicitly supplied snapshot is the caller's current account
        # view and must reach the risk gate even when an injected executor's
        # cached position query is empty or stale.
        open_now = ([dict(position) for position in open_positions or []]
                    if open_positions is not None
                    else self._current_open_positions())
        open_count = len(open_now)
        open_lot = sum(_f(p.get("lot", p.get("volume"))) or 0.0 for p in open_now)
        executed: List[dict] = []

        for magic, strategy in self._enabled_strategies().items():
            symbol = getattr(strategy, "symbol", self.symbol) or self.symbol
            try:
                signals = strategy.generate_signals(df)
            except Exception as exc:  # one bad strategy must not kill the loop
                self.rejections.append({
                    "action": "error", "magic": magic, "symbol": symbol,
                    "reason": f"generate_signals failed: {exc}",
                })
                continue
            if signals is None or len(signals) == 0:
                continue
            last = signals.iloc[-1]
            raw_signal = _f(last.get("signal")) if hasattr(last, "get") \
                else _f(last["signal"])
            if raw_signal is None or raw_signal == 0:
                continue
            signal = 1 if raw_signal > 0 else -1
            action = "buy" if signal == 1 else "sell"
            has_lot_hint = any(name in signals.columns
                               for name in ("requested_lot", "intended_lot"))
            lot = self._lot_for_signal(last, has_lot_hint)

            # Magic isolation: never duplicate a position for the same
            # strategy + symbol.
            if self._has_position(open_now, magic, symbol):
                self.rejections.append({
                    "action": "skipped", "magic": magic, "symbol": symbol,
                    "reason": "strategy already has an open position",
                })
                continue

            price = _f(last.get("close")) if hasattr(last, "get") else None
            sl_price = _f(last.get("sl_price")) if hasattr(last, "get") else None
            tp_price = _f(last.get("tp_price")) if hasattr(last, "get") else None
            bar_time = last.get("time") if hasattr(last, "get") else None

            # Enforce absolute invariants even with an injected risk manager.
            if (sl_price is None or sl_price <= 0 or
                    not math.isfinite(lot) or not 0 < lot <= 0.03):
                self.rejections.append({"action": "rejected", "magic": magic,
                                        "reason": "invalid hard stop-loss or lot"})
                continue

            # Risk gate — every order must pass (hard SL enforced inside).
            if self.risk is not None and hasattr(self.risk, "check_order"):
                ok, reason = self.risk.check_order(
                    action, lot, sl_price, price,
                    open_positions_count=open_count,
                    open_total_lot=open_lot,
                )
                if not ok:
                    self.rejections.append({
                        "action": "rejected", "magic": magic,
                        "symbol": symbol, "side": action, "lot": lot,
                        "sl_price": sl_price, "tp_price": tp_price,
                        "reason": reason,
                    })
                    continue
            elif sl_price is None or sl_price == 0:
                # No risk manager attached: still never send without SL.
                self.rejections.append({
                    "action": "rejected", "magic": magic, "symbol": symbol,
                    "side": action, "reason": "missing hard stop-loss",
                })
                continue

            # Package #64: trading-mode gate (auto / semi / manual),
            # consulted only after the risk gate has passed. Mode auto
            # allows immediate execution; all other modes defer or block.
            mode_note = self._trading_mode_gate(
                action, symbol, sl_price, tp_price, magic, price, bar_time,
                lot=lot)
            if mode_note is not None:
                executed.append(mode_note)
                continue

            try:
                if callable(getattr(self.executor, "open_position", None)):
                    open_position = self.executor.open_position
                    kwargs = {"sl": sl_price, "tp": tp_price,
                              "magic": magic, "symbol": symbol}
                    hint = self._lot_hint_for_signal(last) if has_lot_hint else None
                    if hint is not None and self._supports_keyword(
                            open_position, "cost_per_trade"):
                        kwargs["cost_per_trade"] = 0.36 * (lot / 0.02)
                    result = open_position(signal, lot, price, **kwargs)
                else:
                    result = self._send_order(action, lot, sl_price,
                                              tp_price, magic)
            except Exception as exc:
                self.rejections.append({"action": "rejected", "magic": magic,
                                        "reason": f"executor failed: {exc}"})
                continue
            if result is None or result is False or (isinstance(result, dict) and
                    (result.get("ok") is False or result.get("success") is False)):
                self.rejections.append({"action": "rejected", "magic": magic,
                                        "executor_result": result,
                                        "reason": "executor rejected order"})
                continue
            record = {
                "action": action,
                "symbol": symbol,
                "lot": lot,
                "sl_price": sl_price,
                "tp_price": tp_price,
                "magic": magic,
                "price": price,
                "time": str(bar_time) if bar_time is not None else None,
                "status": "sent",
                "executor_result": result,
            }
            executed.append(record)
            self.history.append(record)
            # Track the new position so later strategies in this same
            # pass (and later bars) respect the limits immediately.
            open_now.append({
                "magic": magic, "symbol": symbol, "action": action,
                "lot": lot, "entry_price": price,
                "sl_price": sl_price, "tp_price": tp_price,
            })
            open_count += 1
            open_lot += lot

        self._open_positions = open_now
        return executed

    # ------------------------------------------------------------------
    # Tick loop: trailing / break-even position management
    # ------------------------------------------------------------------
    def manage_positions(self, tick: dict,
                         open_positions: List[dict]) -> List[dict]:
        """Apply each strategy's on_tick trailing actions.

        Returns the list of stop-modify action dicts produced (each is
        normalised with its strategy magic and forwarded to the
        executor when the executor supports modification).
        """
        if open_positions is not None:
            self.update_open_positions(open_positions)
        if self.scheduler is not None and \
                getattr(self.scheduler, "panicked", False):
            return []
        applied: List[dict] = []
        positions = list(open_positions or [])
        for magic, strategy in self._enabled_strategies().items():
            on_tick = getattr(strategy, "on_tick", None)
            if not callable(on_tick):
                continue
            # Each strategy manages only its own (magic) positions when
            # the position records carry a magic; otherwise it sees all.
            own = [p for p in positions
                   if p.get("magic") is None or
                   int(p.get("magic")) == int(magic)] \
                if any(p.get("magic") is not None for p in positions) \
                else positions
            try:
                actions = on_tick(tick, own) or []
            except Exception as exc:
                self.rejections.append({
                    "action": "error", "magic": magic,
                    "reason": f"on_tick failed: {exc}",
                })
                continue
            for raw in actions:
                if isinstance(raw, dict):
                    record = dict(raw)
                else:  # tolerate simple objects with __dict__
                    record = dict(getattr(raw, "__dict__", {}) or {})
                    if not record:
                        continue
                record.setdefault("type", "modify_sl")
                record.setdefault("magic", magic)
                record.setdefault(
                    "symbol",
                    getattr(strategy, "symbol", self.symbol))
                result = self._forward_modify(record)
                if result is not None:
                    record["executor_result"] = result
                applied.append(record)
                self.history.append(record)
        return applied

    # ------------------------------------------------------------------
    # Panic
    # ------------------------------------------------------------------
    def panic(self, open_positions: Optional[Iterable[dict]] = None
              ) -> List[dict]:
        """Emergency stop: halt risk + scheduler, return close plan."""
        positions = list(open_positions) if open_positions is not None \
            else self._current_open_positions()
        if self.scheduler is not None:
            return self.scheduler.panic(positions)
        if self.risk is not None and hasattr(self.risk, "panic"):
            self.risk.panic()
        return [{
            "action": "close", "ticket": p.get("ticket"),
            "magic": p.get("magic"),
            "symbol": p.get("symbol", self.symbol),
            "lot": p.get("lot"), "reason": "panic",
        } for p in positions]


__all__ = ["AutoTrader", "set_pending_queue", "get_pending_queue"]
