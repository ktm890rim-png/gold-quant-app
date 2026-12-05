"""Account-level risk manager for gold-quant-app.

Responsibilities
----------------
- Per-order gate (``check_order``): hard stop-loss mandatory, lot caps,
  position-count cap, total-lot cap, optional spread filter, halt state.
- Account-level circuit breakers:
  * daily loss limit (percent of day-start equity) -> trading halted
  * peak-to-trough equity drawdown limit -> trading halted
  * consecutive losing trades limit -> trading halted
  * panic switch (manual / emergency) -> trading halted until reset
- ``panic_close_plan``: build the close-all action list used by the
  executor / scheduler when the panic switch fires.

Safety rules encoded here (non-negotiable, see CODEX_TASK.md):
- Every order MUST have a hard SL; an empty/zero SL is rejected.
- Lot above ``hard_max_lot`` is always rejected, no exceptions.
- Once halted (daily loss / drawdown / panic), no new orders pass until
  the halt is explicitly cleared (new trading day or ``reset_panic``).
- This module never places orders itself; it only approves/rejects and
  produces close plans. Execution lives in the gateway / AutoTrader.

Stdlib only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass
class RiskConfig:
    """Risk limits. Defaults match the shared project contract."""

    daily_loss_limit_pct: float = 3.0      # halt when day P&L <= -3% of day-start equity
    max_positions: int = 3                 # max concurrent open positions
    max_total_lot: float = 0.03            # max summed lot over all open positions
    default_lot: float = 0.01              # default order size
    hard_max_lot: float = 0.03             # absolute per-order lot cap (never exceed)
    max_spread_points: int = 350           # reject when spread wider than this (points)
    point: float = 0.01                    # symbol point size (XAUUSD: 0.01)

    # Extra account-level circuit breakers (sane defaults, all enforced).
    max_drawdown_pct: float = 10.0         # halt when equity falls this % below its peak
    max_consecutive_losses: int = 5        # halt after this many losing trades in a row
    max_risk_per_trade_pct: float = 1.0    # max equity % risked to SL on a single order
    contract_size: float = 100.0           # XAUUSD: 1.0 lot = 100 oz

    def __post_init__(self) -> None:
        """Reject invalid limits and prevent callers from raising hard caps."""
        float_fields = (
            "daily_loss_limit_pct", "max_total_lot", "default_lot",
            "hard_max_lot", "point", "max_drawdown_pct",
            "max_risk_per_trade_pct", "contract_size",
        )
        for name in float_fields:
            try:
                value = float(getattr(self, name))
            except (TypeError, ValueError):
                raise ValueError(f"{name} must be a finite number") from None
            if not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
            setattr(self, name, value)

        try:
            positions = float(self.max_positions)
            losses = float(self.max_consecutive_losses)
            spread = float(self.max_spread_points)
        except (TypeError, ValueError):
            raise ValueError("position, loss, and spread limits must be integers") from None
        if not all(math.isfinite(value) and value.is_integer()
                   for value in (positions, losses, spread)):
            raise ValueError("position, loss, and spread limits must be finite integers")
        self.max_positions = int(positions)
        self.max_consecutive_losses = int(losses)
        self.max_spread_points = int(spread)

        if self.daily_loss_limit_pct <= 0:
            raise ValueError("daily_loss_limit_pct must be positive")
        if self.max_positions < 1 or self.max_consecutive_losses < 1:
            raise ValueError("position and consecutive-loss limits must be positive")
        if not 0 < self.hard_max_lot <= 0.03:
            raise ValueError("hard_max_lot cannot exceed 0.03")
        if not 0 < self.default_lot <= self.hard_max_lot:
            raise ValueError("default_lot must be positive and within hard_max_lot")
        if not 0 < self.max_total_lot <= 0.03:
            raise ValueError("max_total_lot must be positive and cannot exceed 0.03")
        if self.default_lot > self.max_total_lot:
            raise ValueError("default_lot cannot exceed max_total_lot")
        if not 0 <= self.max_spread_points <= 350:
            raise ValueError("max_spread_points cannot exceed 350")
        if self.point <= 0 or self.max_drawdown_pct <= 0 or \
                self.max_risk_per_trade_pct <= 0 or self.contract_size <= 0:
            raise ValueError("point, drawdown, risk, and contract size must be positive")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "daily_loss_limit_pct": self.daily_loss_limit_pct,
            "max_positions": self.max_positions,
            "max_total_lot": self.max_total_lot,
            "default_lot": self.default_lot,
            "hard_max_lot": self.hard_max_lot,
            "max_spread_points": self.max_spread_points,
            "point": self.point,
            "max_drawdown_pct": self.max_drawdown_pct,
            "max_consecutive_losses": self.max_consecutive_losses,
            "max_risk_per_trade_pct": self.max_risk_per_trade_pct,
            "contract_size": self.contract_size,
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalise_action(action: Any) -> Optional[int]:
    """Return +1 for long/buy, -1 for short/sell, else None."""
    if isinstance(action, str):
        a = action.strip().lower()
        if a in ("buy", "long", "b", "1"):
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


# ---------------------------------------------------------------------------
# Risk manager
# ---------------------------------------------------------------------------

@dataclass
class RiskManager:
    """Stateful risk gate + circuit breakers for one account."""

    config: RiskConfig = field(default_factory=RiskConfig)

    # Day / equity state
    day_start_equity: Optional[float] = None
    current_equity: Optional[float] = None
    peak_equity: Optional[float] = None

    # Breaker state
    halted: bool = False
    halt_reason: str = ""
    panicked: bool = False
    consecutive_losses: int = 0
    trades_today: int = 0

    # ------------------------------------------------------------------
    # Day lifecycle / equity tracking
    # ------------------------------------------------------------------

    def start_day(self, equity: float) -> None:
        """Begin a new trading day anchored at ``equity``.

        Resets the daily-loss breaker and the consecutive-loss counter.
        A manual panic is NOT cleared here — only ``reset_panic`` clears it.
        """
        equity = float(equity)
        if not math.isfinite(equity) or equity <= 0:
            raise ValueError("equity must be finite and greater than zero")
        self.day_start_equity = equity
        self.current_equity = equity
        if self.peak_equity is None or equity > self.peak_equity:
            self.peak_equity = float(equity)
        self.trades_today = 0
        self.consecutive_losses = 0
        if not self.panicked:
            self.halted = False
            self.halt_reason = ""

    def update_equity(self, equity: float) -> bool:
        """Feed the latest account equity; trip breakers if needed.

        Returns True when trading is halted after this update.
        """
        try:
            equity = float(equity)
        except (TypeError, ValueError):
            self._halt("invalid equity update")
            return True
        if not math.isfinite(equity):
            self._halt("invalid equity update")
            return True
        self.current_equity = equity
        if self.day_start_equity is None:
            # First equity sighting implicitly starts the day.
            if equity <= 0:
                self._halt("invalid equity update")
                return True
            self.start_day(equity)
            return self.halted
        if self.peak_equity is None or equity > self.peak_equity:
            self.peak_equity = equity

        if self.panicked:
            self.halted = True
            return True

        # Daily loss breaker.
        day_loss_pct = (self.day_start_equity - equity) / self.day_start_equity * 100.0 \
            if self.day_start_equity > 0 else 0.0
        if day_loss_pct >= self.config.daily_loss_limit_pct:
            self._halt(
                f"daily loss {day_loss_pct:.2f}% >= limit "
                f"{self.config.daily_loss_limit_pct:.2f}%"
            )
            return True

        # Peak drawdown breaker.
        if self.peak_equity and self.peak_equity > 0:
            dd_pct = (self.peak_equity - equity) / self.peak_equity * 100.0
            if dd_pct >= self.config.max_drawdown_pct:
                self._halt(
                    f"equity drawdown {dd_pct:.2f}% >= limit "
                    f"{self.config.max_drawdown_pct:.2f}%"
                )
                return True

        return self.halted

    def record_trade_result(self, pnl: float) -> bool:
        """Track a closed trade's P&L for the consecutive-loss breaker.

        Returns True when trading is halted after this result.
        """
        try:
            pnl = float(pnl)
        except (TypeError, ValueError):
            self._halt("invalid trade result")
            return True
        if not math.isfinite(pnl):
            self._halt("invalid trade result")
            return True
        self.trades_today += 1
        if pnl < 0:
            self.consecutive_losses += 1
            if self.consecutive_losses >= self.config.max_consecutive_losses:
                self._halt(
                    f"{self.consecutive_losses} consecutive losing trades "
                    f">= limit {self.config.max_consecutive_losses}"
                )
        else:
            self.consecutive_losses = 0
        return self.halted

    # ------------------------------------------------------------------
    # Panic switch
    # ------------------------------------------------------------------

    def panic(self) -> None:
        """Emergency stop: halt all new trading until explicitly reset."""
        self.panicked = True
        self._halt("panic switch engaged")

    def reset_panic(self) -> None:
        """Clear the panic switch and any halt it caused."""
        self.panicked = False
        if self.halted and self.halt_reason.startswith("panic"):
            self.halted = False
            self.halt_reason = ""

    def _halt(self, reason: str) -> None:
        self.halted = True
        self.halt_reason = reason

    # ------------------------------------------------------------------
    # Spread helper (used by gateway / scheduler too)
    # ------------------------------------------------------------------

    def spread_points(self, bid: float, ask: float) -> float:
        """Spread expressed in symbol points."""
        try:
            bid, ask = float(bid), float(ask)
        except (TypeError, ValueError):
            return float("inf")
        if not math.isfinite(bid) or not math.isfinite(ask) or \
                bid <= 0 or ask < bid or self.config.point <= 0:
            return float("inf")
        return (ask - bid) / self.config.point

    def check_spread(self, bid: float, ask: float) -> Tuple[bool, str]:
        pts = self.spread_points(bid, ask)
        if not math.isfinite(pts) or pts > self.config.max_spread_points:
            return False, f"spread {pts:.0f} pts > max {self.config.max_spread_points} pts"
        return True, "spread ok"

    # ------------------------------------------------------------------
    # Per-order gate
    # ------------------------------------------------------------------

    def check_order(
        self,
        action: Any,
        lot: float,
        sl_price: Optional[float],
        price: float,
        open_positions_count: int = 0,
        open_total_lot: float = 0.0,
        spread_points: Optional[float] = None,
    ) -> Tuple[bool, str]:
        """Approve or reject a proposed market order.

        Parameters
        ----------
        action: 1 / 'buy' for long, -1 / 'sell' for short.
        lot: requested volume in lots.
        sl_price: hard stop-loss price. MUST be present and on the correct
            side of ``price``; empty/0/None is rejected unconditionally.
        price: current entry reference price (ask for buy, bid for sell).
        open_positions_count / open_total_lot: current exposure snapshot.
        spread_points: optional current spread in points; when given it is
            checked against ``max_spread_points``.

        Returns (allowed, reason). ``reason`` is 'ok' on approval.
        """
        cfg = self.config

        # 0. Breakers first: a halted account opens nothing.
        if self.panicked:
            return False, "rejected: panic switch engaged"
        if self.halted:
            return False, f"rejected: trading halted ({self.halt_reason})"

        # 1. Action must be a real direction.
        direction = _normalise_action(action)
        if direction is None:
            return False, f"rejected: invalid action {action!r}"

        # 2. Price sanity.
        try:
            price = float(price)
        except (TypeError, ValueError):
            return False, "rejected: invalid price"
        if not math.isfinite(price) or price <= 0:
            return False, "rejected: price must be > 0"

        # 3. HARD STOP-LOSS IS MANDATORY. No SL -> no order, ever.
        if sl_price is None:
            return False, "rejected: missing hard stop-loss (sl_price is None)"
        try:
            sl = float(sl_price)
        except (TypeError, ValueError):
            return False, "rejected: invalid stop-loss price"
        if not math.isfinite(sl) or sl <= 0:
            return False, "rejected: missing hard stop-loss (sl_price <= 0)"
        if direction == 1 and sl >= price:
            return False, "rejected: buy stop-loss must be below entry price"
        if direction == -1 and sl <= price:
            return False, "rejected: sell stop-loss must be above entry price"

        # 4. Lot checks: positive, within hard cap, within total exposure cap.
        try:
            lot = float(lot)
        except (TypeError, ValueError):
            return False, "rejected: invalid lot"
        if not math.isfinite(lot) or lot <= 0:
            return False, "rejected: lot must be > 0"
        if lot > cfg.hard_max_lot:
            return False, (
                f"rejected: lot {lot:.2f} exceeds hard max lot {cfg.hard_max_lot:.2f}"
            )
        try:
            open_total_lot = float(open_total_lot)
            position_count = float(open_positions_count)
        except (TypeError, ValueError):
            return False, "rejected: invalid open-position snapshot"
        if not math.isfinite(position_count) or not position_count.is_integer():
            return False, "rejected: invalid open-position snapshot"
        open_positions_count = int(position_count)
        if not math.isfinite(open_total_lot) or open_total_lot < 0 or \
                open_positions_count < 0:
            return False, "rejected: invalid open-position snapshot"
        proposed_total_lot = open_total_lot + lot
        if not math.isfinite(proposed_total_lot) or \
                proposed_total_lot > cfg.max_total_lot + 1e-9:
            return False, (
                f"rejected: total lot {proposed_total_lot:.2f} would exceed "
                f"max total lot {cfg.max_total_lot:.2f}"
            )

        # 5. Position-count cap.
        if open_positions_count >= cfg.max_positions:
            return False, (
                f"rejected: open positions {open_positions_count} >= "
                f"max positions {cfg.max_positions}"
            )

        # 6. Spread filter (when the caller supplies the current spread).
        if spread_points is not None:
            try:
                spread_points = float(spread_points)
            except (TypeError, ValueError):
                return False, "rejected: invalid spread"
            if not math.isfinite(spread_points) or spread_points < 0:
                return False, "rejected: invalid spread"
            if spread_points > cfg.max_spread_points:
                return False, (
                    f"rejected: spread {spread_points:.0f} pts > max "
                    f"{cfg.max_spread_points} pts"
                )

        # 7. Per-trade risk cap: money risked to SL vs current equity.
        if self.current_equity is not None:
            try:
                equity = float(self.current_equity)
            except (TypeError, ValueError):
                return False, "rejected: invalid current equity"
            if not math.isfinite(equity) or equity <= 0:
                return False, "rejected: invalid current equity"
            risk_money = abs(price - sl) * cfg.contract_size * lot
            risk_pct = risk_money / equity * 100.0
            if not math.isfinite(risk_pct) or risk_pct > cfg.max_risk_per_trade_pct:
                return False, (
                    f"rejected: trade risk {risk_pct:.2f}% of equity > max "
                    f"{cfg.max_risk_per_trade_pct:.2f}% per trade"
                )

        return True, "ok"

    # ------------------------------------------------------------------
    # Panic close plan
    # ------------------------------------------------------------------

    def panic_close_plan(self, positions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Build close-all actions for every open position.

        Each position dict is expected to carry (when available):
        ``ticket``/``id``, ``symbol``, ``type``/``action`` ('buy'/'sell' or
        1/-1), ``volume``/``lot``, ``magic``. The returned actions close the
        position with the opposite market action at its full volume. The
        caller (executor/scheduler) performs the actual sends; engaging the
        panic switch itself is done via :meth:`panic`.
        """
        plan: List[Dict[str, Any]] = []
        for pos in positions or []:
            direction = _normalise_action(
                pos.get("type", pos.get("action", pos.get("direction")))
            )
            if direction is None:
                continue
            volume = pos.get("volume", pos.get("lot", self.config.default_lot))
            try:
                volume = float(volume)
            except (TypeError, ValueError):
                volume = self.config.default_lot
            if not math.isfinite(volume) or volume <= 0:
                continue
            plan.append(
                {
                    "action": "close",
                    "close_action": -direction,  # opposite side to flatten
                    "ticket": pos.get("ticket", pos.get("id")),
                    "symbol": pos.get("symbol", "XAUUSD"),
                    "lot": volume,
                    "magic": pos.get("magic", 0),
                    "reason": "panic_close_all",
                }
            )
        return plan

    # ------------------------------------------------------------------
    # Status snapshot (for API / dashboard)
    # ------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        day_pnl_pct = None
        if self.day_start_equity and self.current_equity is not None \
                and self.day_start_equity > 0:
            day_pnl_pct = (self.current_equity - self.day_start_equity) \
                / self.day_start_equity * 100.0
        return {
            "halted": self.halted,
            "halt_reason": self.halt_reason,
            "panicked": self.panicked,
            "day_start_equity": self.day_start_equity,
            "current_equity": self.current_equity,
            "peak_equity": self.peak_equity,
            "day_pnl_pct": day_pnl_pct,
            "consecutive_losses": self.consecutive_losses,
            "trades_today": self.trades_today,
            "config": self.config.to_dict(),
        }
