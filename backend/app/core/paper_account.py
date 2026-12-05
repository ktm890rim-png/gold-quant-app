"""Built-in paper (demo) account engine for gold-quant-app (package #63).

A fully self-contained virtual trading account: it needs no MT5 terminal,
no broker login and no network, so the whole app (auto / semi-auto /
manual trading, AI panels, risk rules) can be exercised end-to-end in
PAPER mode before any real gateway is attached.

Iron rules enforced here (same as the live path, see CODEX_TASK.md):

- **Hard stop-loss is mandatory.** ``open_position`` rejects any order
  whose SL is missing, zero, or on the wrong side of the fill price.
  ``modify_sltp`` can move a stop but can never remove it
  (``sl=None`` keeps the old stop, ``sl=0`` is rejected).
- **Lot cap.** Default lot 0.01, hard per-position cap 0.03 (from
  :class:`app.core.risk_manager.RiskConfig` when importable, else local
  constants with the same values). Per-magic overrides can tighten this cap.
- Simulated fills: the caller passes a reference price (mid/last);
  a long fills at ``price + spread/2`` and exits at ``price - spread/2``
  (short mirrored), so one round trip costs exactly ``spread_price``
  (default 0.30 for XAUUSD) plus ``cost_per_trade`` (default 0.36 USD).
- PnL uses the per-symbol contract size (XAUUSD 100 oz per 1.0 lot)
  from :mod:`app.core.symbols` when importable, defaulting to 100.

State persists to a JSON file (env ``GOLDQUANT_PAPER_STATE``, default
``backend/data/paper_state.json``) with atomic replace writes, is
loaded on construction, and ``reset()`` restores the starting balance
(env ``GOLDQUANT_PAPER_BALANCE``, default 10000 USD) and clears all
positions and trade history.

Positions use the project-wide shape::

    {ticket, magic, symbol, action (1=long / -1=short), volume,
     entry_price, sl_price, tp_price, open_time, profit}

``profit`` is the floating PnL at the last mark (net of the per-trade
cost, so equity does not jump when a position closes).
"""

from __future__ import annotations

import json
import math
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

__all__ = [
    "PaperAccount",
    "get_paper_account",
    "DEFAULT_START_BALANCE",
    "DEFAULT_LOT",
    "HARD_MAX_LOT",
    "DEFAULT_SPREAD_PRICE",
    "DEFAULT_COST_PER_TRADE",
]

# ---------------------------------------------------------------------------
# Risk defaults: prefer the project's RiskConfig, fall back to the same
# contract values as local constants (import must never hard-fail).
# ---------------------------------------------------------------------------

try:  # package import (backend on sys.path as `app`)
    from .risk_manager import RiskConfig as _RiskConfig
except Exception:  # pragma: no cover - fallback when run as a bare module
    try:
        from risk_manager import RiskConfig as _RiskConfig  # type: ignore
    except Exception:
        _RiskConfig = None  # type: ignore[assignment]

if _RiskConfig is not None:
    _RC = _RiskConfig()
    DEFAULT_LOT = float(_RC.default_lot)
    HARD_MAX_LOT = float(_RC.hard_max_lot)
    _DEFAULT_CONTRACT = float(_RC.contract_size)
else:  # shared project contract values
    DEFAULT_LOT = 0.01
    HARD_MAX_LOT = 0.03
    _DEFAULT_CONTRACT = 100.0

try:
    from .symbols import SYMBOLS as _SYMBOLS
except Exception:  # pragma: no cover
    try:
        from symbols import SYMBOLS as _SYMBOLS  # type: ignore
    except Exception:
        _SYMBOLS = {}  # type: ignore[assignment]

DEFAULT_START_BALANCE = 10000.0
DEFAULT_SPREAD_PRICE = 0.30       # XAUUSD round-trip spread, price units
DEFAULT_COST_PER_TRADE = 0.36     # USD per closed trade
DEFAULT_LEVERAGE = 100


def _contract_size(symbol: str) -> float:
    entry = _SYMBOLS.get(str(symbol).upper()) if isinstance(_SYMBOLS, dict) else None
    if isinstance(entry, dict):
        try:
            return float(entry.get("contract_size") or _DEFAULT_CONTRACT)
        except (TypeError, ValueError):
            return _DEFAULT_CONTRACT
    return _DEFAULT_CONTRACT


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_state_path() -> Path:
    env = os.environ.get("GOLDQUANT_PAPER_STATE", "").strip()
    if env:
        return Path(env).expanduser()
    # backend/app/core/paper_account.py -> backend/data/paper_state.json
    return Path(__file__).resolve().parents[2] / "data" / "paper_state.json"


def _env_start_balance() -> float:
    raw = os.environ.get("GOLDQUANT_PAPER_BALANCE", "").strip()
    if raw:
        try:
            value = float(raw)
            if math.isfinite(value) and value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_START_BALANCE


class PaperAccount:
    """A virtual paper-trading account with simulated fills.

    Parameters
    ----------
    state_path:
        JSON persistence file. ``None`` uses env ``GOLDQUANT_PAPER_STATE``
        or the default under ``backend/data/``. Pass ``":memory:"`` to
        disable persistence entirely (tests).
    start_balance:
        Balance after construction-with-no-state and after ``reset()``.
        ``None`` uses env ``GOLDQUANT_PAPER_BALANCE`` or 10000.
    leverage / currency:
        Account display terms (margin estimate uses the leverage).
    spread_price / cost_per_trade:
        Simulated execution costs (see module docstring).
    cost_per_trade passed to ``open_position``:
        Optional per-position commission override for strategy lot hints;
        omitted orders retain the account's historical fixed fee.
    magic_lot_caps:
        Optional ``{magic: max_lot}`` overrides that tighten the 0.03 cap.
    """

    def __init__(
        self,
        state_path: Optional[str] = None,
        start_balance: Optional[float] = None,
        leverage: int = DEFAULT_LEVERAGE,
        currency: str = "USD",
        spread_price: float = DEFAULT_SPREAD_PRICE,
        cost_per_trade: float = DEFAULT_COST_PER_TRADE,
        magic_lot_caps: Optional[Dict[int, float]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.start_balance = (
            float(start_balance) if start_balance is not None else _env_start_balance()
        )
        self.leverage = int(leverage) if leverage else DEFAULT_LEVERAGE
        self.currency = str(currency or "USD").upper()
        self.spread_price = float(spread_price)
        self.cost_per_trade = float(cost_per_trade)
        self._magic_lot_caps = {int(k): float(v) for k, v in (magic_lot_caps or {}).items()}

        if (not math.isfinite(self.start_balance) or self.start_balance <= 0 or
                self.leverage <= 0 or not math.isfinite(self.spread_price) or
                self.spread_price < 0 or not math.isfinite(self.cost_per_trade) or
                self.cost_per_trade < 0 or any(not math.isfinite(v) or v <= 0
                                              for v in self._magic_lot_caps.values())):
            raise ValueError("invalid paper account configuration")

        if state_path == ":memory:":
            self._state_path: Optional[Path] = None
        elif state_path:
            self._state_path = Path(state_path).expanduser()
        else:
            self._state_path = _default_state_path()

        self.balance = self.start_balance
        self.positions: List[Dict[str, Any]] = []
        self.trades: List[Dict[str, Any]] = []
        self._next_ticket = 1
        self._last_prices: Dict[str, float] = {}

        self._load()

    # ------------------------------------------------------------------
    # Persistence (atomic write; a corrupt file never bricks the account)
    # ------------------------------------------------------------------

    def _load(self) -> None:
        if self._state_path is None or not self._state_path.exists():
            return
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:
            return  # unreadable/corrupt state -> start fresh, never crash
        if not isinstance(data, dict):
            return
        try:
            self.balance = float(data.get("balance", self.start_balance))
            self.start_balance = float(data.get("start_balance", self.start_balance))
            self.currency = str(data.get("currency", self.currency))
            self.leverage = int(data.get("leverage", self.leverage))
            self._next_ticket = int(data.get("next_ticket", 1))
            positions = data.get("positions") or []
            trades = data.get("trades") or []
            self.positions = [dict(p) for p in positions if isinstance(p, dict)]
            self.trades = [dict(t) for t in trades if isinstance(t, dict)]
            last = data.get("last_prices") or {}
            if isinstance(last, dict):
                self._last_prices = {str(k): float(v) for k, v in last.items()}
        except (TypeError, ValueError):
            self.balance = self.start_balance
            self.positions = []
            self.trades = []
            self._next_ticket = 1

    def _save(self) -> None:
        if self._state_path is None:
            return
        payload = {
            "balance": self.balance,
            "start_balance": self.start_balance,
            "currency": self.currency,
            "leverage": self.leverage,
            "next_ticket": self._next_ticket,
            "positions": self.positions,
            "trades": self.trades,
            "last_prices": self._last_prices,
            "saved_at": _now_iso(),
        }
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(self._state_path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self._state_path)  # atomic on POSIX and Windows
        except Exception:
            pass  # persistence failure must never break trading logic

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _lot_cap(self, magic: int) -> float:
        return min(HARD_MAX_LOT, self._magic_lot_caps.get(int(magic), HARD_MAX_LOT))

    def _entry_fill(self, action: int, price: float) -> float:
        half = self.spread_price / 2.0
        return price + half if action == 1 else price - half

    def _exit_fill(self, action: int, price: float) -> float:
        half = self.spread_price / 2.0
        return price - half if action == 1 else price + half

    def _floating(self, pos: Dict[str, Any], ref_price: float) -> float:
        """Floating PnL if the position were closed at ``ref_price``."""
        exit_price = self._exit_fill(int(pos["action"]), float(ref_price))
        gross = (
            int(pos["action"])
            * (exit_price - float(pos["entry_price"]))
            * float(pos["volume"])
            * _contract_size(str(pos["symbol"]))
        )
        cost = float(pos.get("cost_per_trade", self.cost_per_trade))
        return round(gross - cost, 2)

    def _find(self, ticket: int) -> Optional[Dict[str, Any]]:
        for pos in self.positions:
            if int(pos["ticket"]) == int(ticket):
                return pos
        return None

    # ------------------------------------------------------------------
    # Trading operations (all return {"ok": bool, ...} dicts)
    # ------------------------------------------------------------------

    def open_position(
        self,
        action: int,
        volume: Optional[float],
        price: float,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        magic: int = 0,
        symbol: str = "XAUUSD",
        spread_price: Optional[float] = None,
        cost_per_trade: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Open a simulated position. Rejects without a valid hard SL."""
        with self._lock:
            symbol = str(symbol or "XAUUSD").upper()
            if action not in (1, -1):
                return {"ok": False, "error": "action must be 1 (long) or -1 (short)"}
            try:
                ref_price = float(price)
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid price"}
            if not math.isfinite(ref_price) or ref_price <= 0:
                return {"ok": False, "error": "price must be positive"}

            try:
                volume = DEFAULT_LOT if volume is None else float(volume)
                magic = int(magic)
                sl = None if sl is None else float(sl)
                tp = None if tp is None else float(tp)
                spread_price = self.spread_price if spread_price is None else float(spread_price)
                cost_per_trade = (self.cost_per_trade if cost_per_trade is None
                                  else float(cost_per_trade))
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "error": "invalid numeric order value"}
            if (sl is None or not math.isfinite(sl) or sl <= 0 or
                    (tp is not None and (not math.isfinite(tp) or tp < 0)) or
                    not math.isfinite(spread_price) or spread_price < 0 or
                    not math.isfinite(cost_per_trade) or cost_per_trade < 0):
                return {"ok": False, "error": "invalid hard SL, TP or spread"}
            cap = self._lot_cap(magic)
            if not math.isfinite(volume) or volume <= 0:
                return {"ok": False, "error": "volume must be positive"}
            if volume > cap + 1e-9:
                return {
                    "ok": False,
                    "error": f"volume {volume} exceeds per-position lot cap {cap}",
                }

            old_spread = self.spread_price
            if spread_price is not None:
                self.spread_price = float(spread_price)
            try:
                fill = self._entry_fill(action, ref_price)

                # Iron rule: a valid hard stop-loss is mandatory and must
                # sit on the protective side of the fill price.
                if sl is None or float(sl) == 0.0:
                    return {"ok": False,
                            "error": "hard stop-loss (sl) is required; order rejected"}
                sl_f = float(sl)
                if action == 1 and not sl_f < fill:
                    return {"ok": False,
                            "error": "long SL must be below the fill price"}
                if action == -1 and not sl_f > fill:
                    return {"ok": False,
                            "error": "short SL must be above the fill price"}
                tp_f: Optional[float] = None
                if tp is not None and float(tp) != 0.0:
                    tp_f = float(tp)
                    if action == 1 and not tp_f > fill:
                        return {"ok": False,
                                "error": "long TP must be above the fill price"}
                    if action == -1 and not tp_f < fill:
                        return {"ok": False,
                                "error": "short TP must be below the fill price"}
            finally:
                self.spread_price = old_spread

            pos = {
                "ticket": self._next_ticket,
                "magic": int(magic),
                "symbol": symbol,
                "action": int(action),
                "volume": float(volume),
                "entry_price": round(fill, 5),
                "sl_price": sl_f,
                "tp_price": tp_f,
                "open_time": _now_iso(),
                "cost_per_trade": float(cost_per_trade),
                "profit": round(-cost_per_trade, 2),
            }
            pos["profit"] = self._floating(pos, ref_price)
            self._next_ticket += 1
            self.positions.append(pos)
            self._last_prices[symbol] = ref_price
            self._save()
            return {"ok": True, "position": dict(pos), "ticket": pos["ticket"]}

    def _close_at(self, pos: Dict[str, Any], exit_price: float,
                  reason: str) -> Dict[str, Any]:
        """Realise PnL for ``pos`` at an exact exit price. Lock held by caller."""
        gross = (
            int(pos["action"])
            * (float(exit_price) - float(pos["entry_price"]))
            * float(pos["volume"])
            * _contract_size(str(pos["symbol"]))
        )
        cost = float(pos.get("cost_per_trade", self.cost_per_trade))
        net = round(gross - cost, 2)
        self.balance = round(self.balance + net, 2)
        trade = {
            "ticket": pos["ticket"],
            "magic": pos["magic"],
            "symbol": pos["symbol"],
            "action": pos["action"],
            "volume": pos["volume"],
            "entry_price": pos["entry_price"],
            "exit_price": round(float(exit_price), 5),
            "sl_price": pos.get("sl_price"),
            "tp_price": pos.get("tp_price"),
            "open_time": pos.get("open_time"),
            "close_time": _now_iso(),
            "gross_pnl": round(gross, 2),
            "cost": cost,
            "profit": net,
            "close_reason": reason,
        }
        self.trades.append(trade)
        self.positions = [p for p in self.positions
                          if int(p["ticket"]) != int(pos["ticket"])]
        return trade

    def close_position(self, ticket: int, price: float,
                       reason: str = "manual") -> Dict[str, Any]:
        """Close one position at the given reference price (spread applied)."""
        with self._lock:
            pos = self._find(int(ticket))
            if pos is None:
                return {"ok": False, "error": f"no open position with ticket {ticket}"}
            try:
                ref_price = float(price)
            except (TypeError, ValueError):
                return {"ok": False, "error": "invalid price"}
            if not math.isfinite(ref_price) or ref_price <= 0:
                return {"ok": False, "error": "price must be finite and positive"}
            exit_price = self._exit_fill(int(pos["action"]), ref_price)
            trade = self._close_at(pos, exit_price, reason)
            self._last_prices[str(pos["symbol"])] = ref_price
            self._save()
            return {"ok": True, "trade": trade}

    def close_all(self, price_map: Dict[str, float],
                  reason: str = "close_all") -> Dict[str, Any]:
        """Close every position whose symbol has a price in ``price_map``."""
        with self._lock:
            closed: List[Dict[str, Any]] = []
            for pos in list(self.positions):
                ref = price_map.get(str(pos["symbol"]))
                if ref is None:
                    ref = price_map.get(str(pos["symbol"]).upper())
                if ref is None:
                    continue
                try:
                    ref = float(ref)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(ref) or ref <= 0:
                    continue
                exit_price = self._exit_fill(int(pos["action"]), ref)
                closed.append(self._close_at(pos, exit_price, reason))
                self._last_prices[str(pos["symbol"])] = float(ref)
            if closed:
                self._save()
            return {"ok": True, "closed": closed, "count": len(closed)}

    def modify_sltp(self, ticket: int, sl: Optional[float] = None,
                    tp: Optional[float] = None) -> Dict[str, Any]:
        """Tighten SL against the current exit quote; never remove or widen it.

        ``sl=None`` keeps the current stop; ``tp=0`` clears take-profit.
        """
        with self._lock:
            pos = self._find(int(ticket))
            if pos is None:
                return {"ok": False, "error": f"no open position with ticket {ticket}"}
            try:
                sl = None if sl is None else float(sl)
                tp = None if tp is None else float(tp)
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "error": "invalid SL/TP"}
            if ((sl is not None and (not math.isfinite(sl) or sl <= 0)) or
                    (tp is not None and (not math.isfinite(tp) or tp < 0))):
                return {"ok": False, "error": "invalid SL/TP"}
            action = int(pos["action"])
            entry = float(pos["entry_price"])
            new_sl = pos.get("sl_price")
            new_tp = pos.get("tp_price")

            if sl is not None:
                if float(sl) == 0.0:
                    return {"ok": False,
                            "error": "SL cannot be removed (sl=0 rejected)"}
                sl_f = float(sl)
                if sl_f <= 0:
                    return {"ok": False, "error": "SL must be positive"}
                current_sl = float(pos["sl_price"])
                if (action == 1 and sl_f < current_sl) or (action == -1 and sl_f > current_sl):
                    return {"ok": False, "error": "SL may only tighten"}
                ref = self._last_prices.get(str(pos["symbol"]))
                if ref is not None:
                    executable = self._exit_fill(action, ref)
                    if (action == 1 and sl_f >= executable) or (action == -1 and sl_f <= executable):
                        return {"ok": False, "error": "SL must be beyond the current exit quote"}
                new_sl = sl_f
            if tp is not None:
                if float(tp) == 0.0:
                    new_tp = None  # TP may be cleared; SL may not
                else:
                    tp_f = float(tp)
                    if action == 1 and not tp_f > entry:
                        return {"ok": False,
                                "error": "long TP must be above the entry price"}
                    if action == -1 and not tp_f < entry:
                        return {"ok": False,
                                "error": "short TP must be below the entry price"}
                    new_tp = tp_f
            if new_sl is not None and new_tp is not None:
                if action == 1 and not new_sl < new_tp:
                    return {"ok": False, "error": "long SL must be below TP"}
                if action == -1 and not new_sl > new_tp:
                    return {"ok": False, "error": "short SL must be above TP"}

            pos["sl_price"] = new_sl
            pos["tp_price"] = new_tp
            self._save()
            return {"ok": True, "position": dict(pos)}

    # ------------------------------------------------------------------
    # Marking / SL-TP engine
    # ------------------------------------------------------------------

    def mark_to_market(self, price_map: Dict[str, float]) -> Dict[str, Any]:
        """Update floating profit + equity from a ``{symbol: price}`` map."""
        with self._lock:
            for symbol, price in (price_map or {}).items():
                try:
                    value = float(price)
                    if math.isfinite(value) and value > 0:
                        self._last_prices[str(symbol).upper()] = value
                except (TypeError, ValueError):
                    continue
            for pos in self.positions:
                ref = self._last_prices.get(str(pos["symbol"]))
                if ref is not None:
                    pos["profit"] = self._floating(pos, ref)
            account = self._account_snapshot()
            self._save()
            return account

    def check_sltp(self, price_map: Dict[str, float]) -> List[Dict[str, Any]]:
        """Auto-close positions whose SL/TP is hit (SL checked first).

        The trigger level itself is the exit price (standard backtest
        convention). Returns the list of closed trade dicts.
        """
        with self._lock:
            for symbol, price in (price_map or {}).items():
                try:
                    value = float(price)
                    if math.isfinite(value) and value > 0:
                        self._last_prices[str(symbol).upper()] = value
                except (TypeError, ValueError):
                    continue
            closed: List[Dict[str, Any]] = []
            for pos in list(self.positions):
                ref = self._last_prices.get(str(pos["symbol"]))
                if ref is None:
                    continue
                ref = float(ref)
                action = int(pos["action"])
                sl = pos.get("sl_price")
                tp = pos.get("tp_price")
                exit_price: Optional[float] = None
                reason = ""
                if action == 1:
                    if sl is not None and ref <= float(sl):
                        exit_price, reason = float(sl), "sl"
                    elif tp is not None and ref >= float(tp):
                        exit_price, reason = float(tp), "tp"
                else:
                    if sl is not None and ref >= float(sl):
                        exit_price, reason = float(sl), "sl"
                    elif tp is not None and ref <= float(tp):
                        exit_price, reason = float(tp), "tp"
                if exit_price is not None:
                    closed.append(self._close_at(pos, exit_price, reason))
                else:
                    pos["profit"] = self._floating(pos, ref)
            self._save()
            return closed

    # ------------------------------------------------------------------
    # Account views / lifecycle
    # ------------------------------------------------------------------

    def _account_snapshot(self) -> Dict[str, Any]:
        floating = round(sum(float(p.get("profit") or 0.0) for p in self.positions), 2)
        margin = 0.0
        for pos in self.positions:
            margin += (
                float(pos["volume"])
                * _contract_size(str(pos["symbol"]))
                * float(pos["entry_price"])
                / max(self.leverage, 1)
            )
        equity = round(self.balance + floating, 2)
        return {
            "balance": round(self.balance, 2),
            "equity": equity,
            "floating_profit": floating,
            "margin_used": round(margin, 2),
            "free_margin": round(equity - margin, 2),
            "currency": self.currency,
            "leverage": self.leverage,
            "start_balance": self.start_balance,
            "open_positions": len(self.positions),
            "mode": "paper",
        }

    def get_account(self) -> Dict[str, Any]:
        with self._lock:
            return self._account_snapshot()

    def get_positions(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(p) for p in self.positions]

    def get_trades(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(t) for t in self.trades]

    def reset(self) -> Dict[str, Any]:
        """Restore the starting balance; clear positions and trade history."""
        with self._lock:
            self.balance = self.start_balance
            self.positions = []
            self.trades = []
            self._next_ticket = 1
            self._last_prices = {}
            self._save()
            return {"ok": True, "account": self._account_snapshot()}


# ---------------------------------------------------------------------------
# Shared singleton (used by the API layer)
# ---------------------------------------------------------------------------

_SINGLETON: Optional[PaperAccount] = None
_SINGLETON_LOCK = threading.Lock()


def get_paper_account() -> PaperAccount:
    global _SINGLETON
    if _SINGLETON is None:
        with _SINGLETON_LOCK:
            if _SINGLETON is None:
                _SINGLETON = PaperAccount()
    return _SINGLETON
