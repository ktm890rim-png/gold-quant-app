"""Multi-strategy scheduler for the gold-quant-app automation core.

Responsibilities (package #5, TASK_BOARD item 5):

* Keep the registry of strategy instances, keyed by magic number.
* Enable / disable individual strategies by magic.
* Master start / pause switch for the whole automation loop.
* Panic: stop everything, delegate the circuit-breaker to the
  RiskManager (when attached) and produce a close-all plan for the
  currently open positions.

Safety defaults:
* The scheduler starts PAUSED. Nothing trades until start() is called
  explicitly (and, for live trading, GOLDQUANT_LIVE=1 plus the app
  master switch are enforced by the executor layer, not here).
* Panic is sticky: after panic() the scheduler stays halted until
  reset_panic() is called explicitly.

Only stdlib is used here so the module imports anywhere.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Iterable, List, Optional


def _live_allowed() -> bool:
    """Live trading master gate: env flag must be exactly '1'."""
    return os.environ.get("GOLDQUANT_LIVE", "0") == "1"


class StrategyScheduler:
    """Enable/disable + master switch + panic for strategies by magic."""

    def __init__(self, strategies: Optional[Dict[Any, Any]] = None,
                 risk: Any = None) -> None:
        self.risk = risk
        # magic (int) -> strategy instance
        self._strategies: Dict[int, Any] = {}
        # magic (int) -> bool
        self._enabled: Dict[int, bool] = {}
        self.running: bool = False       # master switch, default paused
        self.panicked: bool = False
        self.history: List[dict] = []
        if strategies:
            for key, value in strategies.items():
                self.register(key, value)

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------
    @staticmethod
    def _magic_of(key: Any, value: Any) -> Optional[int]:
        """Resolve the magic number for a strategies-dict entry."""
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
    def _instantiate(key: Any, value: Any) -> Any:
        """Accept a strategy instance or a registry entry dict."""
        if isinstance(value, dict) and "cls" in value:
            cls = value["cls"]
            magic = value.get("magic")
            params = value.get("default_params") or {}
            symbol = value.get("symbol", "XAUUSD")
            return cls(magic_number=int(magic), symbol=symbol,
                       params=dict(params))
        return value

    def register(self, key: Any, value: Any, enabled: bool = True) -> Optional[int]:
        magic = self._magic_of(key, value)
        if magic is None:
            return None
        instance = self._instantiate(key, value)
        self._strategies[magic] = instance
        self._enabled[magic] = bool(enabled)
        return magic

    def unregister(self, magic: int) -> bool:
        magic = int(magic)
        existed = magic in self._strategies
        self._strategies.pop(magic, None)
        self._enabled.pop(magic, None)
        return existed

    # ------------------------------------------------------------------
    # Enable / disable by magic
    # ------------------------------------------------------------------
    def enable(self, magic: int) -> bool:
        magic = int(magic)
        if magic not in self._strategies:
            return False
        self._enabled[magic] = True
        return True

    def disable(self, magic: int) -> bool:
        magic = int(magic)
        if magic not in self._strategies:
            return False
        self._enabled[magic] = False
        return True

    def is_enabled(self, magic: int) -> bool:
        return self._enabled.get(int(magic), False)

    def set_enabled(self, magic: int, enabled: bool) -> bool:
        return self.enable(magic) if enabled else self.disable(magic)

    def enabled_magics(self) -> List[int]:
        return [m for m, on in self._enabled.items() if on]

    def enabled_strategies(self) -> Dict[int, Any]:
        """{magic: strategy instance} for every enabled strategy."""
        return {m: s for m, s in self._strategies.items()
                if self._enabled.get(m, False)}

    def all_strategies(self) -> Dict[int, Any]:
        return dict(self._strategies)

    def get(self, magic: int) -> Any:
        return self._strategies.get(int(magic))

    # ------------------------------------------------------------------
    # Master start / pause
    # ------------------------------------------------------------------
    def start(self) -> bool:
        """Master start. Refuses to start while panicked."""
        if self.panicked:
            return False
        self.running = True
        return True

    def pause(self) -> None:
        self.running = False

    # Backwards/forwards-compatible aliases
    stop = pause
    resume = start

    @property
    def is_running(self) -> bool:
        return self.running and not self.panicked

    # ------------------------------------------------------------------
    # Panic
    # ------------------------------------------------------------------
    def panic(self, open_positions: Optional[Iterable[dict]] = None) -> List[dict]:
        """Halt everything and return a close-all plan.

        Each plan entry is an action dict the caller can hand to the
        executor: {action: 'close', ticket, magic, symbol, reason}.
        Also trips the attached RiskManager's panic, when present.
        """
        self.panicked = True
        self.running = False
        if self.risk is not None and hasattr(self.risk, "panic"):
            try:
                self.risk.panic()
            except Exception:
                pass
        plan: List[dict] = []
        for pos in open_positions or []:
            plan.append({
                "action": "close",
                "ticket": pos.get("ticket"),
                "magic": pos.get("magic"),
                "symbol": pos.get("symbol", "XAUUSD"),
                "lot": pos.get("lot"),
                "reason": "panic",
            })
        self.history.append({"event": "panic", "close_actions": len(plan)})
        return plan

    def reset_panic(self) -> None:
        """Clear the panic latch (does NOT auto-restart the loop)."""
        self.panicked = False
        if self.risk is not None and hasattr(self.risk, "reset_panic"):
            try:
                self.risk.reset_panic()
            except Exception:
                pass
        self.history.append({"event": "reset_panic"})

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------
    def status(self) -> dict:
        return {
            "running": self.running,
            "panicked": self.panicked,
            "live_allowed": _live_allowed(),
            "strategies": {
                m: {
                    "enabled": self._enabled.get(m, False),
                    "name": type(s).__name__,
                    "symbol": getattr(s, "symbol", "XAUUSD"),
                }
                for m, s in self._strategies.items()
            },
        }


# Convenient alias: other packages may refer to it simply as Scheduler.
Scheduler = StrategyScheduler

__all__ = ["StrategyScheduler", "Scheduler"]
