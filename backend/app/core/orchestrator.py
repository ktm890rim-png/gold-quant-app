"""Order orchestrator: position-management decisions as PURE functions.

Package 49. This module decides *what should happen* to open positions —
it never talks to MT5, never sends an order, and keeps no state. The
gateway / AutoTrader layer executes the returned actions.

Inputs
------
positions : iterable of dicts with keys
    ticket, magic, action ("buy"/"sell" or 1/-1), volume, entry_price,
    sl_price, tp_price, open_time (datetime | epoch seconds | ISO str).
    Optional extras the rules use when present:
      original_volume  -- volume at open (partial-TP progress tracking)
      partials_done    -- list of partial-stage indexes already executed
      initial_sl_price -- SL at open (stable R denominator once the stop
                          has been moved, e.g. to breakeven)
      risk_distance    -- explicit per-unit risk distance (wins over the
                          two fields above)
      profit           -- broker-reported floating PnL in money (basket
                          rules prefer it per position when present)
tick : dict with bid/ask (longs exit at bid, shorts at ask) or a plain
    float price, or a dict with price/last/close.
configs : None | OrchestratorConfig | dict | {magic: config}
    Per-strategy (per-magic) overrides win over the global config.
now : datetime | epoch seconds. Pass it explicitly in tests; defaults to
    the current UTC time.

Outputs
-------
A list of action dicts, each at least
    {"type": "close_partial" | "modify_sl" | "close_all",
     "ticket": ..., "volume": ..., "reason": str}
modify_sl actions also carry "new_sl" (and "old_sl"). close_partial
"volume" is the volume TO CLOSE; close_all "volume" is the position's
full remaining volume.

Safety invariants
-----------------
- A stop is NEVER widened: a modify_sl is emitted only when the new stop
  is strictly tighter than the current one (beyond a small step).
- Partial closes never leave a remainder below the lot minimum.
- Basket close-all (group loss limit / profit target) supersedes every
  other rule for that magic's positions.
- Positions without a usable entry price / ticket are skipped, never
  guessed at.

stdlib only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = [
    "OrchestratorConfig",
    "partial_tp_actions",
    "breakeven_actions",
    "timeout_actions",
    "basket_actions",
    "orchestrate",
]

_EPS = 1e-9


# ----------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------
@dataclass
class OrchestratorConfig:
    """Per-strategy position-management knobs (all rules toggleable)."""

    # Partial take-profit: staged plan of (R multiple, fraction of the
    # ORIGINAL volume to have closed cumulatively is NOT assumed; each
    # stage's fraction is of the original volume, stages are cumulative
    # targets). Default: close 50% at +1R, another 25% at +2R.
    partial_tp_enabled: bool = True
    partial_tp_stages: Tuple[Tuple[float, float], ...] = ((1.0, 0.5),
                                                          (2.0, 0.25))
    # Breakeven: once price has moved +breakeven_trigger_r * R in favour,
    # move SL to entry + breakeven_buffer (price units, broker side).
    breakeven_enabled: bool = True
    breakeven_trigger_r: float = 1.0
    breakeven_buffer: float = 0.0
    # Timeout: close a position older than timeout_hours whose floating
    # result at the current price is not positive. None disables.
    timeout_hours: Optional[float] = 48.0
    # Basket (same-magic group), money terms. None disables each rule.
    basket_loss_limit: Optional[float] = None    # e.g. 30.0 -> close all
    basket_profit_target: Optional[float] = None  # e.g. 50.0 -> close all
    contract_size: float = 100.0  # XAUUSD: 1.0 lot = 100 oz
    # Broker volume granularity.
    lot_step: float = 0.01
    min_lot: float = 0.01
    # Ignore stop improvements smaller than this (price units).
    min_sl_step: float = 1e-6


# ----------------------------------------------------------------------
# Small pure helpers
# ----------------------------------------------------------------------
def _f(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _direction(pos: dict) -> int:
    """+1 long, -1 short, 0 unknown."""
    action = pos.get("action", pos.get("type", pos.get("side")))
    if isinstance(action, (int, float)):
        return 1 if action > 0 else (-1 if action < 0 else 0)
    text = str(action or "").strip().lower()
    if text in ("buy", "long", "b", "1"):
        return 1
    if text in ("sell", "short", "s", "-1"):
        return -1
    return 0


def _exit_price(pos: dict, tick: Any) -> Optional[float]:
    """Price at which this position would close right now."""
    if isinstance(tick, (int, float)):
        return _f(tick)
    if not isinstance(tick, dict):
        return None
    direction = _direction(pos)
    bid, ask = _f(tick.get("bid")), _f(tick.get("ask"))
    if direction > 0 and bid is not None:
        return bid
    if direction < 0 and ask is not None:
        return ask
    for key in ("price", "last", "close", "mid"):
        value = _f(tick.get(key))
        if value is not None:
            return value
    return bid if bid is not None else ask


def _to_ts(value: Any) -> Optional[float]:
    """datetime | epoch | ISO string -> epoch seconds (UTC)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        result = dt.timestamp()
        return result if math.isfinite(result) else None
    if isinstance(value, (int, float)):
        result = float(value)
        return result if math.isfinite(result) else None
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        try:
            return _to_ts(datetime.fromisoformat(text))
        except ValueError:
            return None
    return None


def _risk_distance(pos: dict) -> Optional[float]:
    """Per-unit initial risk: |entry - initial SL| (stable across SL moves)."""
    explicit = _f(pos.get("risk_distance"))
    if explicit is not None and explicit > 0:
        return explicit
    entry = _f(pos.get("entry_price", pos.get("open_price")))
    for key in ("initial_sl_price", "sl_price", "sl"):
        sl = _f(pos.get(key))
        if entry is not None and sl is not None and sl > 0:
            dist = abs(entry - sl)
            if dist > _EPS:
                return dist
    return None


def _r_multiple(pos: dict, price: float) -> Optional[float]:
    """Current favourable move in R units (negative when losing)."""
    entry = _f(pos.get("entry_price", pos.get("open_price")))
    dist = _risk_distance(pos)
    direction = _direction(pos)
    if entry is None or dist is None or direction == 0:
        return None
    return direction * (price - entry) / dist


def _pnl_money(pos: dict, price: float, contract_size: float) -> Optional[float]:
    """Floating PnL in account money at `price` (broker `profit` wins)."""
    broker = _f(pos.get("profit"))
    if broker is not None:
        return broker
    entry = _f(pos.get("entry_price", pos.get("open_price")))
    volume = _f(pos.get("volume", pos.get("lot")))
    direction = _direction(pos)
    if entry is None or volume is None or direction == 0:
        return None
    return direction * (price - entry) * volume * contract_size


def _floor_step(volume: float, step: float) -> float:
    if step <= 0:
        return volume
    return math.floor(volume / step + 1e-9) * step


def _cfg_for(configs: Any, magic: Any) -> OrchestratorConfig:
    """Resolve the effective config for one magic number."""
    if configs is None:
        return OrchestratorConfig()
    if isinstance(configs, OrchestratorConfig):
        return configs
    if isinstance(configs, dict):
        per_magic = None
        for key in (magic, str(magic) if magic is not None else None):
            if key is not None and key in configs and \
                    isinstance(configs[key], (dict, OrchestratorConfig)):
                per_magic = configs[key]
                break
        if per_magic is None:
            # A plain dict of field overrides applies globally.
            if configs and all(isinstance(v, (int, float, bool, tuple,
                                              list, type(None)))
                               for v in configs.values()):
                return _apply_overrides(OrchestratorConfig(), configs)
            return OrchestratorConfig()
        base = OrchestratorConfig()
        if isinstance(configs.get("default"),
                      (dict, OrchestratorConfig)):
            base = _as_config(configs["default"])
        return _as_config(per_magic, base)
    return OrchestratorConfig()


def _as_config(value: Any, base: Optional[OrchestratorConfig] = None
               ) -> OrchestratorConfig:
    if isinstance(value, OrchestratorConfig):
        return value
    if isinstance(value, dict):
        return _apply_overrides(base or OrchestratorConfig(), value)
    return base or OrchestratorConfig()


def _apply_overrides(cfg: OrchestratorConfig, overrides: dict
                     ) -> OrchestratorConfig:
    clean = {}
    for key, value in overrides.items():
        if key in cfg.__dataclass_fields__:
            if key == "partial_tp_stages" and isinstance(value, list):
                value = tuple(tuple(stage) for stage in value)
            clean[key] = value
    return replace(cfg, **clean) if clean else cfg


def _valid_positions(positions: Iterable[dict]) -> List[dict]:
    out = []
    for pos in positions or []:
        if not isinstance(pos, dict):
            continue
        if pos.get("ticket", pos.get("position_id")) is None:
            continue
        if _f(pos.get("entry_price", pos.get("open_price"))) is None:
            continue
        if _direction(pos) == 0:
            continue
        out.append(pos)
    return out


def _ticket(pos: dict) -> Any:
    return pos.get("ticket", pos.get("position_id"))


# ----------------------------------------------------------------------
# Rule 1: partial take-profit (staged, by R multiple)
# ----------------------------------------------------------------------
def partial_tp_actions(positions: Iterable[dict], tick: Any,
                         configs: Any = None) -> List[dict]:
    """Close a fraction of each position as price reaches staged R levels.

    Each stage is (r_multiple, fraction_of_original_volume). A stage is
    due when the current R >= its multiple and the cumulatively closed
    fraction (tracked via original_volume and/or the position's
    `partials_done` list) has not yet reached that stage's cumulative
    target. Only the single highest due stage fires per call.
    """
    actions: List[dict] = []
    for pos in _valid_positions(positions):
        cfg = _cfg_for(configs, pos.get("magic"))
        if not cfg.partial_tp_enabled or not cfg.partial_tp_stages:
            continue
        price = _exit_price(pos, tick)
        volume = _f(pos.get("volume", pos.get("lot")))
        if price is None or volume is None or volume <= 0:
            continue
        r_now = _r_multiple(pos, price)
        if r_now is None:
            continue
        original = _f(pos.get("original_volume")) or volume
        already_closed = max(0.0, original - volume)
        closed_frac = already_closed / original if original > 0 else 0.0
        done = set()
        raw_done = pos.get("partials_done") or []
        for idx in raw_done:
            try:
                done.add(int(idx))
            except (TypeError, ValueError):
                continue
        # Find the HIGHEST due stage (price may have gapped past several).
        cumulative = 0.0
        due = None  # (idx, stage_r, cumulative_target)
        for idx, (stage_r, stage_frac) in enumerate(cfg.partial_tp_stages):
            cumulative += float(stage_frac)
            if r_now < float(stage_r):
                continue
            if idx in done or closed_frac >= cumulative - 1e-9:
                continue
            due = (idx, float(stage_r), cumulative)
        if due is None:
            continue
        idx, stage_r, target = due
        close_vol = _floor_step((target - closed_frac) * original,
                                cfg.lot_step)
        # Never leave a sub-minimum remainder behind.
        if volume - close_vol < cfg.min_lot - _EPS:
            close_vol = _floor_step(volume - cfg.min_lot, cfg.lot_step)
        if close_vol < cfg.min_lot - _EPS or close_vol <= 0:
            continue
        actions.append({
            "type": "close_partial",
            "ticket": _ticket(pos),
            "magic": pos.get("magic"),
            "symbol": pos.get("symbol"),
            "volume": round(close_vol, 8),
            "reason": (f"partial TP stage {idx + 1}: price reached "
                       f"{r_now:.2f}R >= {stage_r:.2f}R, closing "
                       f"{close_vol:.2f} of {volume:.2f}"),
            "stage": idx,
            "r_multiple": round(r_now, 4),
            "price": price,
        })
    return actions


# ----------------------------------------------------------------------
# Rule 2: breakeven stop move (never widens)
# ----------------------------------------------------------------------
def breakeven_actions(positions: Iterable[dict], tick: Any,
                      configs: Any = None) -> List[dict]:
    """After a +trigger R favourable move, move SL to entry + buffer."""
    actions: List[dict] = []
    for pos in _valid_positions(positions):
        cfg = _cfg_for(configs, pos.get("magic"))
        if not cfg.breakeven_enabled:
            continue
        price = _exit_price(pos, tick)
        if price is None:
            continue
        r_now = _r_multiple(pos, price)
        if r_now is None or r_now < cfg.breakeven_trigger_r:
            continue
        entry = _f(pos.get("entry_price", pos.get("open_price")))
        direction = _direction(pos)
        new_sl = entry + direction * cfg.breakeven_buffer
        old_sl = _f(pos.get("sl_price", pos.get("sl")))
        # NEVER widen: the new stop must be strictly tighter.
        if old_sl is not None and old_sl > 0:
            tighter = (new_sl - old_sl) if direction > 0 else (old_sl - new_sl)
            if tighter <= cfg.min_sl_step:
                continue
        actions.append({
            "type": "modify_sl",
            "ticket": _ticket(pos),
            "magic": pos.get("magic"),
            "symbol": pos.get("symbol"),
            "volume": _f(pos.get("volume", pos.get("lot"))),
            "new_sl": float(new_sl),
            "old_sl": old_sl,
            "reason": (f"breakeven: price reached {r_now:.2f}R >= "
                       f"{cfg.breakeven_trigger_r:.2f}R, SL -> entry "
                       f"{entry} {'+' if direction > 0 else '-'} buffer "
                       f"{cfg.breakeven_buffer}"),
            "r_multiple": round(r_now, 4),
            "price": price,
        })
    return actions


# ----------------------------------------------------------------------
# Rule 3: timeout close (old and not in profit)
# ----------------------------------------------------------------------
def timeout_actions(positions: Iterable[dict], tick: Any,
                    configs: Any = None, now: Any = None) -> List[dict]:
    """Close positions older than max_hours that are not in profit."""
    now_ts = _to_ts(now) if now is not None else \
        datetime.now(timezone.utc).timestamp()
    actions: List[dict] = []
    for pos in _valid_positions(positions):
        cfg = _cfg_for(configs, pos.get("magic"))
        if cfg.timeout_hours is None:
            continue
        opened = _to_ts(pos.get("open_time", pos.get("time_open")))
        if opened is None or now_ts is None:
            continue
        age_hours = (now_ts - opened) / 3600.0
        if age_hours < cfg.timeout_hours:
            continue
        price = _exit_price(pos, tick)
        if price is None:
            continue
        pnl = _pnl_money(pos, price, cfg.contract_size)
        if pnl is None or pnl > 0:
            continue  # in profit (or unknown) -> timeout does not apply
        volume = _f(pos.get("volume", pos.get("lot")))
        actions.append({
            "type": "close_all",
            "ticket": _ticket(pos),
            "magic": pos.get("magic"),
            "symbol": pos.get("symbol"),
            "volume": volume,
            "reason": (f"timeout: open {age_hours:.1f}h >= "
                       f"{cfg.timeout_hours:.1f}h and not in profit "
                       f"(floating {pnl:.2f})"),
            "age_hours": round(age_hours, 3),
            "price": price,
        })
    return actions


# ----------------------------------------------------------------------
# Rule 4: basket management per magic group
# ----------------------------------------------------------------------
def basket_actions(positions: Iterable[dict], tick: Any,
                   configs: Any = None) -> List[dict]:
    """Group-level circuit breakers, evaluated per magic number.

    - Group floating loss reaches basket_loss_limit  -> close ALL of it.
    - Group floating profit reaches basket_profit_target -> close ALL.
    Emits one close_all action per position in the triggered group.
    """
    groups: Dict[Any, List[dict]] = {}
    for pos in _valid_positions(positions):
        groups.setdefault(pos.get("magic"), []).append(pos)
    actions: List[dict] = []
    for magic, group in groups.items():
        cfg = _cfg_for(configs, magic)
        if cfg.basket_loss_limit is None and cfg.basket_profit_target is None:
            continue
        total = 0.0
        complete = True
        for pos in group:
            price = _exit_price(pos, tick)
            pnl = _pnl_money(pos, price, cfg.contract_size) \
                if price is not None else None
            if pnl is None:
                complete = False
                break
            total += pnl
        if not complete:
            continue
        trigger = None
        if cfg.basket_loss_limit is not None and \
                total <= -abs(cfg.basket_loss_limit):
            trigger = (f"basket loss limit: magic {magic} group floating "
                       f"{total:.2f} <= -{abs(cfg.basket_loss_limit):.2f}, "
                       f"closing all {len(group)} positions")
        elif cfg.basket_profit_target is not None and \
                total >= cfg.basket_profit_target:
            trigger = (f"basket profit target: magic {magic} group floating "
                       f"{total:.2f} >= {cfg.basket_profit_target:.2f}, "
                       f"closing all {len(group)} positions")
        if trigger is None:
            continue
        for pos in group:
            actions.append({
                "type": "close_all",
                "ticket": _ticket(pos),
                "magic": magic,
                "symbol": pos.get("symbol"),
                "volume": _f(pos.get("volume", pos.get("lot"))),
                "reason": trigger,
                "group_pnl": round(total, 4),
            })
    return actions


# ----------------------------------------------------------------------
# Combined pass
# ----------------------------------------------------------------------
def orchestrate(positions: Iterable[dict], tick: Any,
                configs: Any = None, now: Any = None) -> List[dict]:
    """Run every rule once and return the combined action list.

    Precedence: a basket close-all for a magic supersedes all other
    actions for that magic's positions in this pass; a timeout close
    supersedes partial-TP / breakeven for that ticket. Partial-TP and
    breakeven may both fire for one position (partial first).
    """
    positions = _valid_positions(positions)
    basket = basket_actions(positions, tick, configs)
    basket_magics = {a.get("magic") for a in basket}
    rest = [p for p in positions if p.get("magic") not in basket_magics]

    timeouts = timeout_actions(rest, tick, configs, now=now)
    timeout_tickets = {a.get("ticket") for a in timeouts}
    rest = [p for p in rest if _ticket(p) not in timeout_tickets]

    partials = partial_tp_actions(rest, tick, configs)
    breakevens = breakeven_actions(rest, tick, configs)
    return basket + timeouts + partials + breakevens
