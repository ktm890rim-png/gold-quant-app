"""MT5 order executor for gold-quant-app (package #20).

GoldOrderExecutor(symbol='XAUUSD', max_spread_points=350, dry_run=True)

Responsibilities
----------------
* Spread protection: spread is computed in *points* from the symbol
  point size -- ``spread_points = (ask - bid) / point`` -- and orders
  are refused when it exceeds ``max_spread_points``.
* Hard stop-loss: every market order MUST carry a non-empty, non-zero
  SL on the correct side of the entry price. No SL -> reject, always.
* Lot cap: default lot 0.01, hard maximum 0.03. ``lot > 0.03`` -> reject.
* Magic isolation: every request carries the caller's ``magic`` number
  verbatim, so strategies never touch each other's positions.
* Deviation + filling-mode fallback: requests carry a deviation and
  are tried with the symbol's filling mode first, then FOK -> IOC ->
  RETURN until the broker accepts one.
* DRY_RUN by default: in dry-run the executor never calls
  ``order_send``; it validates everything and returns a simulated
  success with the full request echoed back.
* Live gate: a real send (``dry_run=False``) is refused unless the
  environment variable ``GOLDQUANT_LIVE`` is exactly ``'1'`` AND
  ``GOLDQUANT_MASTER_LIVE_ENABLED`` is on (checked for every send).

Safety (non-negotiable, see CODEX_TASK.md / shared contract)
------------------------------------------------------------
* Default ``dry_run=True`` (paper). Live requires ``dry_run=False``
  AND ``GOLDQUANT_LIVE=1`` AND the master switch
  ``GOLDQUANT_MASTER_LIVE_ENABLED=1``.
* No credentials anywhere in this module; MT5 login is the
  connector's job and reads env only.
* This module never imports or touches ``~/workspace/mt5-trader``.
* ``MetaTrader5`` import is guarded: the module imports and works
  (in dry-run / validation mode) without the package installed.
  Tests load this file via importlib and may inject a fake
  ``MetaTrader5`` module into ``sys.modules``; the executor resolves
  the module lazily on every call so such fakes are honoured.

Stdlib only.
"""

from __future__ import annotations

import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

try:  # Guarded: package is Windows/terminal-only in practice.
    import MetaTrader5 as _mt5_imported  # type: ignore
except Exception:  # ImportError or any platform error
    _mt5_imported = None  # type: ignore


# ---------------------------------------------------------------------------
# Constants (mirrors of the MT5 values, so logic works without the package)
# ---------------------------------------------------------------------------

HARD_MAX_LOT = 0.03
DEFAULT_LOT = 0.01
DEFAULT_POINT = 0.01  # XAUUSD point size
DEFAULT_DEVIATION_POINTS = 50

# MT5 trade retcodes (subset we rely on).
RETCODE_DONE = 10009
RETCODE_DONE_PARTIAL = 10010
RETCODE_INVALID_FILL = 10030  # unsupported filling mode -> try next mode
RETCODE_REJECT = 10006

# MT5 enum fallbacks (used only when the real package is absent).
_ORDER_TYPE_BUY = 0
_ORDER_TYPE_SELL = 1
_TRADE_ACTION_DEAL = 1
_TRADE_ACTION_SLTP = 6
_ORDER_TIME_GTC = 0
_ORDER_FILLING_FOK = 0
_ORDER_FILLING_IOC = 1
_ORDER_FILLING_RETURN = 2
# symbol_info.trade_filling_mode bit flags.
_FILLING_FLAG_FOK = 1
_FILLING_FLAG_IOC = 2


def _resolve_mt5(override: Any = None) -> Any:
    """Return the MetaTrader5 module to use right now (or None).

    Priority: explicit override -> a module already present in
    ``sys.modules`` (this is how tests inject a fake) -> the module
    imported at load time.
    """
    if override is not None:
        return override
    injected = sys.modules.get("MetaTrader5")
    if injected is not None:
        return injected
    return _mt5_imported


def _attr(obj: Any, *names: str, default: Any = None) -> Any:
    """Read the first present attribute/key from an MT5 struct/dict."""
    if obj is None:
        return default
    for name in names:
        if isinstance(obj, dict):
            if name in obj and obj[name] is not None:
                return obj[name]
        else:
            value = getattr(obj, name, None)
            if value is not None:
                return value
    return default


def _normalise_action(action: Any) -> Optional[int]:
    """Return +1 for buy/long, -1 for sell/short, else None."""
    if isinstance(action, str):
        a = action.strip().lower()
        if a in ("buy", "long", "b", "1", "+1"):
            return 1
        if a in ("sell", "short", "s", "-1"):
            return -1
        return None
    if isinstance(action, (int, float)):
        if action > 0:
            return 1
        if action < 0:
            return -1
    return None


def _live_env_enabled() -> bool:
    """True only when GOLDQUANT_LIVE is exactly '1' (checked live)."""
    return os.environ.get("GOLDQUANT_LIVE", "") == "1"


def _reject(reason: str, request: Optional[dict] = None) -> Dict[str, Any]:
    """Uniform rejection result (tests may read ok/error/reason)."""
    return {
        "ok": False,
        "success": False,
        "status": "rejected",
        "error": reason,
        "reason": reason,
        "message": reason,
        "retcode": None,
        "order": None,
        "deal": None,
        "ticket": None,
        "request": request,
    }


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class GoldOrderExecutor:
    """Validating market-order executor with dry-run simulation.

    Parameters
    ----------
    symbol: instrument, default ``'XAUUSD'``.
    max_spread_points: refuse orders when the current spread is wider
        than this many points (default 350).
    dry_run: default True. When True, no real order is ever sent; a
        simulated success echoing the request is returned. When False,
        a real send is attempted *only* if ``GOLDQUANT_LIVE == '1'``
        and the app master switch is on and MetaTrader5 is available.
    deviation: slippage tolerance in points (default 50).
    point: symbol point size fallback when MT5 is unavailable
        (default 0.01 for XAUUSD).
    hard_max_lot: per-order lot cap; can only tighten the absolute 0.03 cap.
    mt5: optional MetaTrader5 module override (used by tests).
    """

    def __init__(
        self,
        symbol: str = "XAUUSD",
        max_spread_points: int = 350,
        dry_run: bool = True,
        deviation: int = DEFAULT_DEVIATION_POINTS,
        point: float = DEFAULT_POINT,
        hard_max_lot: float = HARD_MAX_LOT,
        mt5: Any = None,
        **kwargs: Any,
    ) -> None:
        # Tolerate alias kwargs without breaking the contract signature.
        if "deviation_points" in kwargs:
            deviation = kwargs.pop("deviation_points")
        if "max_lot" in kwargs:
            hard_max_lot = kwargs.pop("max_lot")
        if mt5 is None and "mt5_module" in kwargs:
            mt5 = kwargs.pop("mt5_module")
        self.symbol = symbol or "XAUUSD"
        self.max_spread_points = int(max_spread_points)
        self.dry_run = bool(dry_run)
        self.deviation = int(deviation)
        # Alias kept for callers that use the longer name.
        self.deviation_points = self.deviation
        self.point = float(point) if point else DEFAULT_POINT
        self.hard_max_lot = min(float(hard_max_lot), HARD_MAX_LOT)
        if not math.isfinite(self.hard_max_lot) or self.hard_max_lot <= 0:
            raise ValueError("hard_max_lot must be finite and positive")
        self.max_lot = self.hard_max_lot
        self._mt5_override = mt5
        self.last_spread_points: Optional[float] = None
        self.last_request: Optional[Dict[str, Any]] = None
        self.history: List[Dict[str, Any]] = []
        self._sim_ticket = 900_000_000  # simulated ticket counter

    # ------------------------------------------------------------------
    # MT5 access helpers
    # ------------------------------------------------------------------

    @property
    def mt5(self) -> Any:
        """The MetaTrader5 module in effect right now (or None)."""
        return _resolve_mt5(self._mt5_override)

    def mt5_available(self) -> bool:
        return self.mt5 is not None

    def _symbol_info(self) -> Any:
        mt5 = self.mt5
        if mt5 is None:
            return None
        fn = getattr(mt5, "symbol_info", None)
        if not callable(fn):
            return None
        try:
            return fn(self.symbol)
        except Exception:
            return None

    def _symbol_tick(self) -> Any:
        mt5 = self.mt5
        if mt5 is None:
            return None
        fn = getattr(mt5, "symbol_info_tick", None)
        if not callable(fn):
            return None
        try:
            return fn(self.symbol)
        except Exception:
            return None

    def symbol_point(self) -> float:
        """Point size: live symbol info first, configured fallback next."""
        info = self._symbol_info()
        point = _attr(info, "point", "trade_tick_size")
        try:
            point = float(point) if point is not None else None
        except (TypeError, ValueError):
            point = None
        if point and math.isfinite(point) and point > 0:
            return point
        return self.point if self.point > 0 else DEFAULT_POINT

    # ------------------------------------------------------------------
    # Spread: computed in points from the symbol point
    # ------------------------------------------------------------------

    def current_spread_points(
        self, bid: Optional[float] = None, ask: Optional[float] = None
    ) -> Optional[float]:
        """Current spread in points, or None when no prices are known.

        Explicit ``bid``/``ask`` win; otherwise the live tick is read
        from MT5. ``spread_points = (ask - bid) / point``.
        """
        if bid is None or ask is None:
            tick = self._symbol_tick()
            if tick is not None:
                if bid is None:
                    bid = _attr(tick, "bid")
                if ask is None:
                    ask = _attr(tick, "ask")
        if bid is None or ask is None:
            return None
        try:
            bid_f, ask_f = float(bid), float(ask)
        except (TypeError, ValueError):
            return None
        point = self.symbol_point()
        if (not all(math.isfinite(v) for v in (bid_f, ask_f, point))
                or point <= 0 or bid_f <= 0 or ask_f < bid_f):
            return None
        spread = (ask_f - bid_f) / point
        self.last_spread_points = spread
        return spread

    # Alias names other packages / tests may use.
    def get_spread_points(
        self, bid: Optional[float] = None, ask: Optional[float] = None
    ) -> Optional[float]:
        return self.current_spread_points(bid=bid, ask=ask)

    def spread_points(
        self, bid: Optional[float] = None, ask: Optional[float] = None
    ) -> Optional[float]:
        return self.current_spread_points(bid=bid, ask=ask)

    def check_spread(
        self, bid: Optional[float] = None, ask: Optional[float] = None
    ) -> Tuple[bool, str]:
        """Return (safe, reason) for the current / supplied spread."""
        spread = self.current_spread_points(bid=bid, ask=ask)
        if spread is None:
            return self.dry_run, "spread unknown or invalid (paper only)"
        if spread > self.max_spread_points:
            return False, (
                f"spread {spread:.0f} pts > max {self.max_spread_points} pts"
            )
        return True, f"spread ok ({spread:.0f} pts)"

    def check_spread_safe(
        self, bid: Optional[float] = None, ask: Optional[float] = None
    ) -> bool:
        """Contract API: True when the spread is within the limit.

        Accepts optional bid/ask so tests can drive it without a tick;
        with no arguments it reads the live tick via MT5.
        """
        safe, _reason = self.check_spread(bid=bid, ask=ask)
        return bool(safe)

    # ------------------------------------------------------------------
    # Request building: deviation, magic isolation, filling fallback
    # ------------------------------------------------------------------

    def _filling_modes(self) -> List[int]:
        """Ordered filling modes to try: symbol's mode, then FOK/IOC/RETURN."""
        mt5 = self.mt5
        fok = getattr(mt5, "ORDER_FILLING_FOK", _ORDER_FILLING_FOK) if mt5 else _ORDER_FILLING_FOK
        ioc = getattr(mt5, "ORDER_FILLING_IOC", _ORDER_FILLING_IOC) if mt5 else _ORDER_FILLING_IOC
        ret = getattr(mt5, "ORDER_FILLING_RETURN", _ORDER_FILLING_RETURN) if mt5 else _ORDER_FILLING_RETURN
        ordered: List[int] = []
        info = self._symbol_info()
        flags = _attr(info, "trade_filling_mode", "filling_mode")
        try:
            flags = int(flags) if flags is not None else None
        except (TypeError, ValueError):
            flags = None
        if flags is not None:
            if flags & _FILLING_FLAG_FOK:
                ordered.append(fok)
            if flags & _FILLING_FLAG_IOC:
                ordered.append(ioc)
            # RETURN is the mode when neither FOK nor IOC flag is set.
            if not ordered:
                ordered.append(ret)
        for mode in (fok, ioc, ret):
            if mode not in ordered:
                ordered.append(mode)
        return ordered

    def _entry_price(self, direction: int) -> Optional[float]:
        tick = self._symbol_tick()
        if tick is None:
            return None
        raw = _attr(tick, "ask") if direction == 1 else _attr(tick, "bid")
        try:
            price = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            price = None
        return price if price and price > 0 else None

    def build_request(
        self,
        direction: int,
        lot: float,
        sl_price: float,
        tp_price: Optional[float],
        magic: int,
        price: Optional[float] = None,
        filling: Optional[int] = None,
        comment: str = "",
    ) -> Dict[str, Any]:
        """Build the MT5 order request dict (magic-isolated)."""
        mt5 = self.mt5
        order_type = (
            getattr(mt5, "ORDER_TYPE_BUY", _ORDER_TYPE_BUY)
            if direction == 1
            else getattr(mt5, "ORDER_TYPE_SELL", _ORDER_TYPE_SELL)
        ) if mt5 else (_ORDER_TYPE_BUY if direction == 1 else _ORDER_TYPE_SELL)
        if price is None:
            price = self._entry_price(direction)
        modes = self._filling_modes()
        request: Dict[str, Any] = {
            "action": getattr(mt5, "TRADE_ACTION_DEAL", _TRADE_ACTION_DEAL)
            if mt5 else _TRADE_ACTION_DEAL,
            "symbol": self.symbol,
            "volume": float(lot),
            "type": order_type,
            "price": float(price) if price else 0.0,
            "sl": float(sl_price),
            "tp": float(tp_price) if tp_price else 0.0,
            "deviation": int(self.deviation),
            "magic": int(magic),
            "comment": comment or f"goldquant:{int(magic)}",
            "type_time": getattr(mt5, "ORDER_TIME_GTC", _ORDER_TIME_GTC)
            if mt5 else _ORDER_TIME_GTC,
            "type_filling": filling if filling is not None else modes[0],
        }
        return request

    # ------------------------------------------------------------------
    # Market orders
    # ------------------------------------------------------------------

    def send_market_order(
        self,
        action: Any,
        lot: float = DEFAULT_LOT,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        magic: int = 0,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Validate and (unless dry-run) send a market order.

        Contract signature: ``send_market_order(action, lot, sl, tp,
        magic) -> dict``. Keyword aliases ``sl_price``, ``tp_price``,
        ``magic_number``, ``price`` and ``comment`` are also accepted
        so AutoTrader / API callers using those names work unchanged.

        Refusals (``ok=False``): missing/zero SL, SL on the wrong side
        of the entry price, ``lot <= 0`` or ``lot > 0.03``, invalid
        action, spread wider than ``max_spread_points``, and any live
        send attempted while ``dry_run`` semantics forbid it or while
        ``GOLDQUANT_LIVE != '1'``.
        """
        # --- alias resolution -------------------------------------------
        if sl is None:
            sl = kwargs.pop("sl_price", None)
        if tp is None:
            tp = kwargs.pop("tp_price", None)
        if not magic:
            magic = kwargs.pop("magic_number", 0) or 0
        price_hint = kwargs.pop("price", None)
        comment = str(kwargs.pop("comment", "") or "")

        direction = _normalise_action(action)
        if direction is None:
            return _reject(f"rejected: invalid action {action!r}")

        # --- lot ---------------------------------------------------------
        try:
            lot = float(lot)
        except (TypeError, ValueError):
            return _reject("rejected: invalid lot")
        if not math.isfinite(lot) or lot <= 0:
            return _reject("rejected: lot must be > 0")
        if lot > HARD_MAX_LOT or not math.isfinite(self.hard_max_lot) or lot > self.hard_max_lot:
            return _reject(
                f"rejected: lot {lot:.2f} exceeds hard max lot "
                f"{self.hard_max_lot:.2f}"
            )

        # --- hard stop-loss is mandatory ---------------------------------
        if sl is None:
            return _reject("rejected: missing hard stop-loss (sl is None)")
        try:
            sl_price = float(sl)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return _reject("rejected: invalid stop-loss price")
        if not math.isfinite(sl_price) or sl_price <= 0:
            return _reject("rejected: missing hard stop-loss (sl <= 0)")

        tp_price: Optional[float] = None
        if tp is not None:
            try:
                tp_price = float(tp)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return _reject("rejected: invalid take-profit price")
            if not math.isfinite(tp_price):
                return _reject("rejected: invalid take-profit price")
            if tp_price is not None and tp_price <= 0:
                tp_price = None

        try:
            magic_int = int(magic)
        except (TypeError, ValueError):
            return _reject(f"rejected: invalid magic {magic!r}")

        # --- entry price + SL/TP side sanity (when a price is known) -----
        entry_price: Optional[float] = None
        if price_hint is not None:
            try:
                entry_price = float(price_hint)
            except (TypeError, ValueError):
                return _reject("rejected: invalid entry price")
            if not math.isfinite(entry_price) or entry_price <= 0:
                return _reject("rejected: invalid entry price")
        if entry_price is None:
            entry_price = self._entry_price(direction)
        if entry_price is not None and entry_price > 0:
            if direction == 1 and sl_price >= entry_price:
                return _reject("rejected: buy stop-loss must be below entry price")
            if direction == -1 and sl_price <= entry_price:
                return _reject("rejected: sell stop-loss must be above entry price")
            if tp_price is not None:
                if direction == 1 and tp_price <= entry_price:
                    return _reject("rejected: buy take-profit must be above entry price")
                if direction == -1 and tp_price >= entry_price:
                    return _reject("rejected: sell take-profit must be below entry price")

        # --- spread protection -------------------------------------------
        safe, reason = self.check_spread()
        if not safe:
            return _reject(f"rejected: {reason}")

        request = self.build_request(
            direction, lot, sl_price, tp_price, magic_int,
            price=entry_price, comment=comment,
        )
        self.last_request = dict(request)

        # --- dry-run: simulate, never touch the broker --------------------
        if self.dry_run:
            return self._simulated_fill(request, direction)

        # --- live gate -----------------------------------------------------
        if not _live_env_enabled():
            return _reject(
                "rejected: live send refused: GOLDQUANT_LIVE != '1' "
                "(set GOLDQUANT_LIVE=1 to allow live trading)",
                request=request,
            )
        if not self._master_enabled():
            return _reject("rejected: live send refused: master switch off", request=request)
        # Live entries always use a fresh executable quote, never a caller's
        # historical price hint. Validate the hard stop against that quote.
        info = self._symbol_info()
        try:
            point = float(_attr(info, "point"))
        except (TypeError, ValueError):
            point = 0.0
        quote = self._entry_price(direction)
        if (not math.isfinite(point) or point <= 0 or quote is None
                or not math.isfinite(quote) or quote <= 0):
            return _reject("rejected: live quote / symbol point unavailable", request=request)
        if (direction == 1 and sl_price >= quote) or (direction == -1 and sl_price <= quote):
            return _reject("rejected: stop-loss on wrong side of live quote", request=request)
        if tp_price is not None and ((direction == 1 and tp_price <= quote)
                                     or (direction == -1 and tp_price >= quote)):
            return _reject("rejected: take-profit on wrong side of live quote", request=request)
        request["price"] = quote
        mt5 = self.mt5
        if mt5 is None or not callable(getattr(mt5, "order_send", None)):
            return _reject(
                "rejected: live send refused: MetaTrader5 package / "
                "order_send unavailable",
                request=request,
            )
        account_info = getattr(mt5, "account_info", None)
        if callable(account_info):
            try:
                mode = _attr(account_info(), "margin_mode")
            except Exception:
                mode = None
            # Netting combines every strategy's same-symbol exposure into
            # one position; magic tags cannot isolate it. Real terminals
            # must report hedging mode before opening any strategy order.
            if mode != getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2):
                return _reject("rejected: hedging account required for magic isolation", request=request)
        return self._send_live(request)

    # Callable alias: AutoTrader also accepts executor(action, ...) and
    # objects exposing .execute(...).
    def execute(self, action: Any, lot: float = DEFAULT_LOT,
                sl: Optional[float] = None, tp: Optional[float] = None,
                magic: int = 0, **kwargs: Any) -> Dict[str, Any]:
        return self.send_market_order(action, lot, sl, tp, magic, **kwargs)

    __call__ = execute

    def _simulated_fill(self, request: Dict[str, Any],
                        direction: int) -> Dict[str, Any]:
        self._sim_ticket += 1
        ticket = self._sim_ticket
        result = {
            "ok": True,
            "success": True,
            "status": "dry_run_filled",
            "simulated": True,
            "dry_run": True,
            "mode": "DRY_RUN",
            "retcode": RETCODE_DONE,
            "order": ticket,
            "deal": ticket,
            "ticket": ticket,
            "price": request.get("price", 0.0),
            "volume": request.get("volume"),
            "symbol": self.symbol,
            "action": "buy" if direction == 1 else "sell",
            "magic": request.get("magic"),
            "spread_points": self.last_spread_points,
            "comment": "dry-run simulated fill (no order sent)",
            "request": dict(request),
        }
        self.history.append(dict(result))
        return result

    @staticmethod
    def _master_enabled() -> bool:
        # Read on every send, including filling fallback and position changes.
        return os.environ.get("GOLDQUANT_MASTER_LIVE_ENABLED", "").strip().lower() in (
            "1", "true", "yes", "on")

    def _owned_position(self, ticket: Any, symbol: str, magic: int) -> Any:
        """Fail closed if the live ticket cannot be verified by symbol/magic."""
        try:
            positions = self.mt5.positions_get(ticket=int(ticket))
            for position in positions or ():
                if (int(_attr(position, "ticket")) == int(ticket)
                        and _attr(position, "symbol") == symbol
                        and int(_attr(position, "magic")) == magic):
                    return position
        except Exception:
            pass
        return None

    def _send_live(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Real send with filling-mode fallback (FOK -> IOC -> RETURN)."""
        mt5 = self.mt5
        last_result: Any = None
        last_error = ""
        for filling in self._filling_modes():
            attempt = dict(request)
            attempt["type_filling"] = filling
            if self.dry_run or not _live_env_enabled() or not self._master_enabled():
                return _reject("rejected: live gate closed before send", request=attempt)
            try:
                result = mt5.order_send(attempt)
            except Exception:
                # Delivery is uncertain: retrying could duplicate a filled
                # order. Only explicit INVALID_FILL permits another attempt.
                return _reject("order_send outcome unknown; reconcile before retry", request=attempt)
            last_result = result
            retcode = _attr(result, "retcode")
            try:
                retcode = int(retcode) if retcode is not None else None
            except (TypeError, ValueError):
                retcode = None
            if retcode in (RETCODE_DONE, RETCODE_DONE_PARTIAL):
                out = {
                    "ok": True,
                    "success": True,
                    "status": "filled",
                    "simulated": False,
                    "dry_run": False,
                    "mode": "LIVE",
                    "retcode": retcode,
                    "order": _attr(result, "order"),
                    "deal": _attr(result, "deal"),
                    "ticket": _attr(result, "order", "deal"),
                    "price": _attr(result, "price", default=attempt.get("price")),
                    "volume": _attr(result, "volume", default=attempt.get("volume")),
                    "symbol": self.symbol,
                    "magic": attempt.get("magic"),
                    "comment": _attr(result, "comment", "") or "",
                    "request": dict(attempt),
                }
                self.history.append(dict(out))
                return out
            if retcode == RETCODE_INVALID_FILL:
                continue  # unsupported filling mode -> fallback to next
            return _reject(
                f"rejected: broker retcode {retcode} "
                f"({_attr(result, 'comment', '') or last_error})",
                request=attempt,
            )
        detail = _attr(last_result, "comment", "") if last_result is not None else last_error
        return _reject(
            f"rejected: order_send failed for all filling modes ({detail})",
            request=request,
        )

    # ------------------------------------------------------------------
    # Position management (used by AutoTrader.manage_positions)
    # ------------------------------------------------------------------

    def modify_position(self, action: Any, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        """Apply a stop-modify action ({ticket, sl_price, ...}).

        In dry-run this is simulated; live it sends TRADE_ACTION_SLTP
        and still requires GOLDQUANT_LIVE=1 plus the master switch.
        """
        if isinstance(action, dict):
            ticket = action.get("ticket", action.get("position"))
            new_sl = action.get("sl_price", action.get("sl", action.get("new_sl")))
            new_tp = action.get("tp_price", action.get("tp", action.get("new_tp")))
            symbol = action.get("symbol", self.symbol)
            magic_val = action.get("magic", 0)
        else:
            ticket = action
            new_sl = args[0] if args else kwargs.get("sl_price", kwargs.get("sl"))
            new_tp = kwargs.get("tp_price", kwargs.get("tp"))
            symbol = kwargs.get("symbol", self.symbol)
            magic_val = kwargs.get("magic", 0)
        if ticket is None:
            return _reject("rejected: modify requires a position ticket")
        try:
            new_sl = float(new_sl)
            new_tp = float(new_tp) if new_tp is not None else None
            magic_val = int(magic_val or 0)
            ticket = int(ticket)
        except (TypeError, ValueError, OverflowError):
            return _reject("rejected: invalid position modification")
        if (ticket <= 0 or not math.isfinite(new_sl) or new_sl <= 0
                or (new_tp is not None and (not math.isfinite(new_tp) or new_tp < 0))):
            return _reject("rejected: modify requires a valid new stop-loss")
        request = {
            "action": getattr(self.mt5, "TRADE_ACTION_SLTP", _TRADE_ACTION_SLTP)
            if self.mt5 else _TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": symbol,
            "sl": float(new_sl),  # type: ignore[arg-type]
            "tp": float(new_tp) if new_tp else 0.0,
            "magic": int(magic_val or 0),
        }
        self.last_request = dict(request)
        if self.dry_run:
            return {"ok": True, "success": True, "status": "dry_run_modified",
                    "simulated": True, "dry_run": True, "ticket": ticket,
                    "request": dict(request)}
        if not _live_env_enabled():
            return _reject("rejected: live modify refused: GOLDQUANT_LIVE != '1'",
                           request=request)
        mt5 = self.mt5
        if mt5 is None or not callable(getattr(mt5, "order_send", None)):
            return _reject("rejected: MetaTrader5 unavailable for modify",
                           request=request)
        if not self._master_enabled():
            return _reject("rejected: live management refused: master switch off", request=request)
        owned = self._owned_position(ticket, symbol, int(magic_val or 0))
        if owned is None:
            return _reject("rejected: position ticket/symbol/magic mismatch", request=request)
        if request.get("action") == getattr(mt5, "TRADE_ACTION_SLTP", _TRADE_ACTION_SLTP):
            tick = self._symbol_tick()
            try:
                side = int(_attr(owned, "type"))
                quote = float(_attr(tick, "bid" if side == 0 else "ask"))
            except (TypeError, ValueError, OverflowError):
                return _reject("rejected: modification quote unavailable", request=request)
            if (side not in (0, 1) or not math.isfinite(quote) or quote <= 0
                    or (side == 0 and new_sl >= quote)
                    or (side == 1 and new_sl <= quote)):
                return _reject("rejected: stop-loss on wrong side of quote", request=request)
            # Omitting TP preserves it instead of silently deleting it.
            if new_tp is None:
                request["tp"] = float(_attr(owned, "tp", default=0) or 0)
        if self.dry_run or not _live_env_enabled() or not self._master_enabled():
            return _reject("rejected: live gate closed before send", request=request)
        try:
            result = mt5.order_send(request)
        except Exception:
            return _reject("order_send outcome unknown; reconcile before retry", request=request)
        retcode = _attr(result, "retcode")
        ok = retcode in (RETCODE_DONE, RETCODE_DONE_PARTIAL)
        return {"ok": bool(ok), "success": bool(ok),
                "status": "modified" if ok else "rejected",
                "retcode": retcode, "ticket": ticket, "request": dict(request),
                "comment": _attr(result, "comment", "") or ""}

    # Aliases AutoTrader probes for.
    apply_action = modify_position
    modify = modify_position

    def close_position(self, position: Any, **kwargs: Any) -> Dict[str, Any]:
        """Reduce an existing position with an opposite, ticket-bound deal.

        Hard SL is mandatory for every opening order. A closing deal binds
        ``position`` to an existing ticket instead of opening new exposure;
        live sends verify its symbol, magic, direction and available volume.
        """
        if isinstance(position, dict):
            ticket = position.get("ticket", position.get("id"))
            volume = position.get("volume", position.get("lot", DEFAULT_LOT))
            pos_type = position.get("type", position.get("action"))
            magic_val = position.get("magic", 0)
            symbol = position.get("symbol", self.symbol)
        else:
            ticket, volume, pos_type = position, DEFAULT_LOT, None
            magic_val, symbol = kwargs.get("magic", 0), self.symbol
        # MT5 position types are 0=BUY / 1=SELL, unlike strategy signs.
        if isinstance(position, dict) and "type" in position:
            direction = 1 if pos_type in (0, "0") else -1 if pos_type in (1, "1") else None
        else:
            direction = _normalise_action(pos_type)
        try:
            ticket, volume, magic_val = int(ticket), float(volume), int(magic_val or 0)
        except (TypeError, ValueError, OverflowError):
            return _reject("rejected: invalid close position")
        if ticket <= 0 or direction is None or not math.isfinite(volume) or not 0 < volume <= HARD_MAX_LOT:
            return _reject("rejected: close requires known direction and volume <= 0.03")
        if symbol != self.symbol:
            return _reject("rejected: close symbol does not match executor")
        close_direction = -direction
        tick = self._symbol_tick()
        price = None
        if tick is not None:
            price = _attr(tick, "bid") if close_direction == -1 else _attr(tick, "ask")
        request = {
            "action": getattr(self.mt5, "TRADE_ACTION_DEAL", _TRADE_ACTION_DEAL)
            if self.mt5 else _TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(volume),
            "type": (
                getattr(self.mt5, "ORDER_TYPE_SELL", _ORDER_TYPE_SELL)
                if close_direction == -1
                else getattr(self.mt5, "ORDER_TYPE_BUY", _ORDER_TYPE_BUY)
            ) if self.mt5 else (_ORDER_TYPE_SELL if close_direction == -1 else _ORDER_TYPE_BUY),
            "position": ticket,
            "price": float(price) if price else 0.0,
            "deviation": int(self.deviation),
            "magic": int(magic_val or 0),
            "comment": f"goldquant:close:{int(magic_val or 0)}",
            "type_time": getattr(self.mt5, "ORDER_TIME_GTC", _ORDER_TIME_GTC)
            if self.mt5 else _ORDER_TIME_GTC,
            "type_filling": self._filling_modes()[0],
        }
        self.last_request = dict(request)
        if self.dry_run:
            return {"ok": True, "success": True, "status": "dry_run_closed",
                    "simulated": True, "dry_run": True, "ticket": ticket,
                    "request": dict(request)}
        if not _live_env_enabled():
            return _reject("rejected: live close refused: GOLDQUANT_LIVE != '1'",
                           request=request)
        mt5 = self.mt5
        if mt5 is None or not callable(getattr(mt5, "order_send", None)):
            return _reject("rejected: MetaTrader5 unavailable for close",
                           request=request)
        if not self._master_enabled():
            return _reject("rejected: live close refused: master switch off", request=request)
        owned = self._owned_position(ticket, symbol, magic_val)
        if owned is None or volume > float(_attr(owned, "volume", default=0)):
            return _reject("rejected: position ticket/symbol/magic/volume mismatch", request=request)
        if _attr(owned, "type") != (0 if direction == 1 else 1):
            return _reject("rejected: close direction mismatch", request=request)
        if price is None or not math.isfinite(float(price)) or float(price) <= 0:
            return _reject("rejected: close quote unavailable", request=request)
        if self.dry_run or not _live_env_enabled() or not self._master_enabled():
            return _reject("rejected: live gate closed before send", request=request)
        try:
            result = mt5.order_send(request)
        except Exception:
            return _reject("order_send outcome unknown; reconcile before retry", request=request)
        retcode = _attr(result, "retcode")
        ok = retcode in (RETCODE_DONE, RETCODE_DONE_PARTIAL)
        return {"ok": bool(ok), "success": bool(ok),
                "status": "closed" if ok else "rejected", "retcode": retcode,
                "ticket": ticket, "request": dict(request)}

    def panic_close_all(self, positions: Optional[List[dict]] = None) -> List[Dict[str, Any]]:
        """Close every supplied position (panic path)."""
        return [self.close_position(p) for p in (positions or [])]

    close_all_positions = panic_close_all
    close_all = panic_close_all

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "dry_run": self.dry_run,
            "mode": "DRY_RUN" if self.dry_run else "LIVE",
            "live_env_enabled": _live_env_enabled(),
            "master_live_enabled": self._master_enabled(),
            "live_ready": bool(not self.dry_run and _live_env_enabled()
                               and self._master_enabled() and self.mt5_available()),
            "max_spread_points": self.max_spread_points,
            "last_spread_points": self.last_spread_points,
            "spread_safe": self.check_spread_safe(),
            "point": self.symbol_point(),
            "deviation": self.deviation,
            "hard_max_lot": self.hard_max_lot,
            "mt5_available": self.mt5_available(),
            "orders_sent": len(self.history),
        }

    def __repr__(self) -> str:
        return (f"GoldOrderExecutor(symbol={self.symbol!r}, "
                f"max_spread_points={self.max_spread_points!r}, "
                f"dry_run={self.dry_run!r})")


# Convenience module-level helpers / aliases.
OrderExecutor = GoldOrderExecutor

__all__ = ["GoldOrderExecutor", "OrderExecutor", "HARD_MAX_LOT"]
