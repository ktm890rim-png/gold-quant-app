"""Trading mode switch for gold-quant-app (package #64).

One global mode decides what happens to a strategy signal at the exact
moment it would be executed:

``auto`` (default)
    Signals execute immediately after the RiskManager gate — the
    behaviour the app shipped with (packages #5/#22). Nothing about the
    risk checks changes: hard SL mandatory, lot cap, daily-loss halt.

``semi`` (半自动）
    Signals do NOT execute. They are placed in a pending-confirmation
    queue (see :class:`app.core.manual_trader.PendingQueue`); an order
    is sent only after the user explicitly approves the queued signal
    in the app. Queued signals expire (default 120 s) — a stale signal
    is never executed late. Approval still runs the full risk-checked
    path (ManualTrader -> RiskManager -> executor).

``manual`` （手动）
    Signals are notify-only: the AutoTrader records a
    ``manual_mode_signal`` note and never sends anything. All trading
    is done by the user through ManualTrader (manual open / close /
    modify), still behind the same risk gate.

The mode is module-level state so every component (AutoTrader, API
routes, frontend) reads the same value. The initial value comes from
the ``GOLDQUANT_TRADING_MODE`` environment variable when it holds a
valid mode; anything else falls back to ``auto``. Changing the mode
never weakens a safety rule: it only decides *who* confirms execution.

Stdlib only.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Dict, Tuple

MODES = ("auto", "semi", "manual")
DEFAULT_MODE = "auto"
ENV_VAR = "GOLDQUANT_TRADING_MODE"

_MODE_DESCRIPTIONS = {
    "auto": "全自动：信号过风控后立即执行",
    "semi": "半自动：信号进入待确认队列，用户批准后才执行",
    "manual": "手动：信号仅提示不执行，开平仓全由用户手动操作",
}


def _normalise(mode: Any) -> str:
    """Return a valid mode string for ``mode`` or raise ValueError."""
    value = str(mode or "").strip().lower()
    if value not in MODES:
        raise ValueError(
            "invalid trading mode {!r}; expected one of {}".format(
                mode, "|".join(MODES)))
    return value


def _initial_mode() -> str:
    raw = os.environ.get(ENV_VAR)
    if raw:
        try:
            return _normalise(raw)
        except ValueError:
            pass  # a typo'd env value must never break startup
    return DEFAULT_MODE


class TradingMode:
    """Thread-safe holder for the current trading mode."""

    def __init__(self, mode: Any = None) -> None:
        self._lock = threading.Lock()
        self._mode = _normalise(mode) if mode is not None else _initial_mode()

    def get(self) -> str:
        with self._lock:
            return self._mode

    def set(self, mode: Any) -> Dict[str, Any]:
        """Switch mode; returns {ok, mode, previous, reason}."""
        try:
            value = _normalise(mode)
        except ValueError as exc:
            return {"ok": False, "mode": self.get(), "reason": str(exc)}
        with self._lock:
            previous = self._mode
            self._mode = value
        return {"ok": True, "mode": value, "previous": previous,
                "reason": "ok"}

    def describe(self) -> Dict[str, Any]:
        mode = self.get()
        return {"mode": mode, "modes": list(MODES),
                "description": _MODE_DESCRIPTIONS[mode]}


# ---------------------------------------------------------------------------
# Module-level singleton + plain functions (the shared project contract)
# ---------------------------------------------------------------------------

_STATE = TradingMode()


def get_mode() -> str:
    """Current trading mode: 'auto' | 'semi' | 'manual'."""
    return _STATE.get()


def set_mode(mode: Any) -> Dict[str, Any]:
    """Set the trading mode; returns {ok, mode, previous, reason}."""
    return _STATE.set(mode)


def get_trading_mode() -> str:
    return _STATE.get()


def set_trading_mode(mode: Any) -> Dict[str, Any]:
    return _STATE.set(mode)


def current_mode() -> str:
    return _STATE.get()


def mode_status() -> Dict[str, Any]:
    """Snapshot for API / dashboard display."""
    return _STATE.describe()


def is_auto() -> bool:
    return _STATE.get() == "auto"


def is_semi() -> bool:
    return _STATE.get() == "semi"


def is_manual() -> bool:
    return _STATE.get() == "manual"


__all__ = [
    "MODES", "DEFAULT_MODE", "ENV_VAR", "TradingMode",
    "get_mode", "set_mode", "get_trading_mode", "set_trading_mode",
    "current_mode", "mode_status", "is_auto", "is_semi", "is_manual",
]
