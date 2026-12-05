"""Manual + semi-auto trading for gold-quant-app (package #64).

Two pieces:

``ManualTrader``
    The user's own hands, behind the same wall as the robots. Wraps an
    injected executor (paper account or MT5 gateway executor — anything
    duck-typed with ``send_order`` / ``send_market_order`` /
    ``close_position`` / ``modify_position`` style methods) and an
    optional RiskManager. Every manual market order:

    * MUST carry a hard stop-loss — missing/invalid/wrong-side SL is
      hard-rejected with a Chinese reason, before anything is sent;
    * is capped at the hard lot limit (RiskManager config
      ``hard_max_lot``, 0.03 by project rule);
    * passes ``RiskManager.check_order`` when a risk manager is
      attached (halt state, position/lot limits, spread, per-trade
      risk) — a manual order gets NO bypass around the risk gate.

    ``modify`` can only *tighten* a stop (or move it to break-even /
    into profit): a new SL worse than the position's current SL is
    rejected, and removing the SL is rejected outright.

``PendingQueue``
    The semi-auto confirmation queue. Strategy signals (mode ``semi``,
    see ``trading_mode.py``) are enqueued with an expiry (default
    120 s). ``approve(id)`` executes the stored signal exactly once
    through ManualTrader's risk-checked path; ``reject(id)`` discards
    it and it never executes; expired entries can never be approved.

Every action returns ``{ok, reason, ...}`` and is written to
``core/audit_log`` when that module is importable (guarded — auditing
never breaks trading).

Stdlib only.
"""

from __future__ import annotations

import inspect
import math
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

HARD_MAX_LOT = 0.03          # project rule: never above 0.03, no exceptions
DEFAULT_LOT = 0.01
DEFAULT_TTL_SECONDS = 120.0  # semi-auto signals go stale fast


# ---------------------------------------------------------------------------
# Audit (guarded): one shared AuditLog when audit_log is importable
# ---------------------------------------------------------------------------

_SHARED_AUDIT: Any = None
_SHARED_AUDIT_TRIED = False


def _get_shared_audit() -> Any:
    global _SHARED_AUDIT, _SHARED_AUDIT_TRIED
    if _SHARED_AUDIT_TRIED:
        return _SHARED_AUDIT
    _SHARED_AUDIT_TRIED = True
    for path in (".audit_log", "audit_log"):
        try:
            if path.startswith("."):
                from . import audit_log as mod
            else:
                import audit_log as mod  # type: ignore
            _SHARED_AUDIT = mod.AuditLog(actor="manual")
            break
        except Exception:
            _SHARED_AUDIT = None
    return _SHARED_AUDIT


def _audit(audit: Any, event_type: str, message: str, **kw: Any) -> None:
    if audit is None:
        return
    try:
        audit.log(event_type, message, **kw)
    except Exception:
        pass  # auditing must never break trading


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _normalise_action(action: Any) -> Optional[int]:
    """+1 long/buy, -1 short/sell, else None (mirrors risk_manager)."""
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


def _f(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _result_ok(result: Any) -> bool:
    if isinstance(result, dict):
        if "ok" in result:
            return bool(result["ok"])
        if "success" in result:
            return bool(result["success"])
        return True
    if result is None:
        return False
    return bool(result)


def _result_reason(result: Any, default: str = "") -> str:
    if isinstance(result, dict):
        for key in ("reason", "error", "message", "status"):
            val = result.get(key)
            if val:
                return str(val)
    return default


def _call_flex(fn: Callable, shapes: List[Callable[[], Any]]) -> Any:
    """Try call shapes in order; a shape that raises TypeError falls
    through to the next. A returned dict (even ok:False) is a real
    answer and is returned immediately."""
    last_exc: Optional[Exception] = None
    for shape in shapes:
        try:
            return shape()
        except TypeError as exc:
            last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise TypeError("no callable shape for %r" % (fn,))


# ---------------------------------------------------------------------------
# ManualTrader
# ---------------------------------------------------------------------------

class ManualTrader:
    """Risk-checked manual trading over an injected executor."""

    def __init__(self, executor: Any, risk_manager: Any = None,
                 audit: Any = None, default_symbol: str = "XAUUSD",
                 magic: int = 0, default_lot: float = DEFAULT_LOT,
                 risk: Any = None) -> None:
        self.executor = executor
        self.risk = risk_manager if risk_manager is not None else risk
        self.audit = audit if audit is not None else _get_shared_audit()
        self.default_symbol = default_symbol
        self.magic = int(magic)
        self.default_lot = float(default_lot)

    # -- limits -----------------------------------------------------------

    @property
    def hard_max_lot(self) -> float:
        cfg = getattr(self.risk, "config", None)
        cap = _f(getattr(cfg, "hard_max_lot", None)) if cfg is not None else None
        return min(cap, HARD_MAX_LOT) if cap and cap > 0 else HARD_MAX_LOT

    # -- position probing (same duck-typing as AutoTrader) ---------------

    def _positions(self) -> List[dict]:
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
        return []

    def _find_position(self, ticket: Any,
                       positions: Optional[List[dict]] = None) -> Optional[dict]:
        for pos in (positions if positions is not None else self._positions()):
            pos_ticket = pos.get("ticket", pos.get("id"))
            if pos_ticket is not None and str(pos_ticket) == str(ticket):
                return pos
        return None

    # -- executor dispatch --------------------------------------------------

    def _send(self, symbol: str, action: str, lot: float,
              sl_price: float, tp_price: Optional[float], price: float) -> Any:
        ex = self.executor
        if callable(getattr(ex, "open_position", None)):
            return ex.open_position(1 if action == "buy" else -1, lot, price,
                                    sl=sl_price, tp=tp_price, magic=self.magic,
                                    symbol=symbol)
        for name in ("send_order", "send_market_order", "execute"):
            fn = getattr(ex, name, None)
            if callable(fn):
                return _call_flex(fn, [
                    lambda fn=fn: fn(action, lot, sl_price, tp_price, self.magic),
                    lambda fn=fn: fn(symbol, action, lot, sl_price, tp_price),
                    lambda fn=fn: fn(action=action, lot=lot, sl_price=sl_price,
                                     tp_price=tp_price, magic=self.magic),
                    lambda fn=fn: fn(symbol=symbol, action=action, lot=lot,
                                     sl_price=sl_price, tp_price=tp_price,
                                     price=price, magic=self.magic),
                    lambda fn=fn: fn({"symbol": symbol, "action": action,
                                      "lot": lot, "sl_price": sl_price,
                                      "tp_price": tp_price, "price": price,
                                      "magic": self.magic}),
                ])
        if callable(ex):
            return ex(action, lot, sl_price, tp_price, self.magic)
        raise TypeError("executor exposes no send_order/send_market_order")

    def _close(self, position: Optional[dict], ticket: Any) -> Any:
        ex = self.executor
        if callable(getattr(ex, "open_position", None)) and position is not None:
            symbol = position.get("symbol", self.default_symbol)
            price = getattr(ex, "_last_prices", {}).get(symbol)
            if price is None:
                return {"ok": False, "reason": "missing current paper price"}
            return ex.close_position(ticket, price)
        for name in ("close_position", "close"):
            fn = getattr(ex, name, None)
            if callable(fn):
                shapes = []
                if position is not None:
                    shapes.append(lambda fn=fn: fn(position))
                shapes += [
                    lambda fn=fn: fn(ticket),
                    lambda fn=fn: fn(ticket=ticket),
                ]
                return _call_flex(fn, shapes)
        raise TypeError("executor exposes no close_position")

    def _modify(self, ticket: Any, sl_price: Optional[float],
                tp_price: Optional[float], symbol: str, magic: int) -> Any:
        ex = self.executor
        if callable(getattr(ex, "modify_sltp", None)):
            return ex.modify_sltp(ticket, sl=sl_price, tp=tp_price)
        action = {"ticket": ticket, "sl_price": sl_price,
                  "tp_price": tp_price, "symbol": symbol, "magic": magic}
        for name in ("modify_position", "apply_action", "modify"):
            fn = getattr(ex, name, None)
            if callable(fn):
                return _call_flex(fn, [
                    lambda fn=fn: fn(action),
                    lambda fn=fn: fn(ticket, sl_price),
                    lambda fn=fn: fn(ticket, sl_price=sl_price, tp_price=tp_price),
                    lambda fn=fn: fn(ticket=ticket, sl_price=sl_price,
                                     tp_price=tp_price),
                ])
        raise TypeError("executor exposes no modify_position")

    # -- market order -------------------------------------------------------

    def market_order(self, symbol: Optional[str] = None, action: Any = None,
                     lot: Optional[float] = None,
                     sl_price: Optional[float] = None,
                     tp_price: Optional[float] = None,
                     price: Optional[float] = None) -> Dict[str, Any]:
        """Place a manual market order — hard SL mandatory, lot capped,
        full RiskManager gate when attached."""
        symbol = str(symbol or self.default_symbol).upper()
        base: Dict[str, Any] = {"symbol": symbol, "magic": self.magic}

        def reject(reason: str, **extra: Any) -> Dict[str, Any]:
            out = {"ok": False, "reason": reason, **base, **extra}
            _audit(self.audit, "reject", reason, symbol=symbol,
                   magic=self.magic, payload=dict(out))
            return out

        direction = _normalise_action(action)
        if direction is None:
            return reject(f"拒绝：方向无效（action={action!r}），只能是 buy/sell")
        side = "buy" if direction == 1 else "sell"

        entry = _f(price)
        if entry is None or entry <= 0:
            return reject("拒绝：缺少有效现价，无法校验止损方向")

        # HARD STOP-LOSS — missing/invalid/wrong-side is rejected here,
        # before the risk manager and before anything reaches the executor.
        if sl_price is None:
            return reject("拒绝：手动下单必须带硬止损，未提供止损价")
        sl = _f(sl_price)
        if sl is None or sl <= 0:
            return reject("拒绝：止损价无效，硬止损必须为正数")
        if direction == 1 and sl >= entry:
            return reject(f"拒绝：买入止损（{sl}）必须低于现价（{entry}）")
        if direction == -1 and sl <= entry:
            return reject(f"拒绝：卖出止损（{sl}）必须高于现价（{entry}）")

        tp = _f(tp_price) if tp_price is not None else None
        if tp_price is not None:
            if tp is None or tp < 0:
                return reject("拒绝：止盈价无效")
            if tp == 0:
                tp = None  # 0 means "no TP" in broker convention
            elif direction == 1 and tp <= entry:
                return reject(f"拒绝：买入止盈（{tp}）必须高于现价（{entry}）")
            elif direction == -1 and tp >= entry:
                return reject(f"拒绝：卖出止盈（{tp}）必须低于现价（{entry}）")

        volume = _f(lot) if lot is not None else self.default_lot
        if volume is None or volume <= 0:
            return reject("拒绝：手数无效，必须为正数")
        if volume > self.hard_max_lot + 1e-9:
            return reject(
                f"拒绝：手数 {volume:.2f} 超过硬上限 {self.hard_max_lot:.2f} 手")

        # Full risk gate — manual orders get no bypass.
        if self.risk is not None and hasattr(self.risk, "check_order"):
            positions = self._positions()
            open_count = len(positions)
            open_lot = sum(_f(p.get("lot", p.get("volume"))) or 0.0
                           for p in positions)
            ok, reason = self.risk.check_order(
                side, volume, sl, entry,
                open_positions_count=open_count, open_total_lot=open_lot)
            if not ok:
                return reject(str(reason), action=side, lot=volume,
                              sl_price=sl, tp_price=tp, price=entry)

        try:
            result = self._send(symbol, side, volume, sl, tp, entry)
        except Exception as exc:
            return reject(f"拒绝：执行器下单失败：{exc}", action=side,
                          lot=volume, sl_price=sl, tp_price=tp, price=entry)
        ok = _result_ok(result)
        out = {"ok": ok,
               "reason": "ok" if ok else _result_reason(result, "执行器拒绝下单"),
               "action": side, "lot": volume, "sl_price": sl,
               "tp_price": tp, "price": entry,
               "executor_result": result, **base}
        _audit(self.audit, "order" if ok else "reject",
               f"manual market order {side} {volume} {symbol} @ {entry}",
               symbol=symbol, magic=self.magic, payload=dict(out))
        return out

    # -- close ---------------------------------------------------------------

    def close(self, ticket: Any) -> Dict[str, Any]:
        """Close one position by ticket."""
        if ticket is None or str(ticket) == "":
            out = {"ok": False, "reason": "拒绝：平仓必须提供持仓 ticket"}
            _audit(self.audit, "reject", out["reason"], payload=dict(out))
            return out
        position = self._find_position(ticket)
        try:
            result = self._close(position, ticket)
        except Exception as exc:
            out = {"ok": False, "reason": f"平仓失败：执行器异常：{exc}",
                   "ticket": ticket}
            _audit(self.audit, "reject", out["reason"], payload=dict(out))
            return out
        ok = _result_ok(result)
        out = {"ok": ok,
               "reason": "ok" if ok else _result_reason(result, "执行器拒绝平仓"),
               "ticket": ticket, "executor_result": result}
        if position is not None:
            out["symbol"] = position.get("symbol", self.default_symbol)
            out["magic"] = position.get("magic", self.magic)
        _audit(self.audit, "fill" if ok else "reject",
               f"manual close ticket={ticket}", payload=dict(out))
        return out

    def close_all(self, positions: Optional[List[dict]] = None) -> Dict[str, Any]:
        """Close every open position (given list, else probed live)."""
        targets = [dict(p) for p in positions] if positions is not None \
            else self._positions()
        results: List[Dict[str, Any]] = []
        closed: List[Any] = []
        ex = self.executor
        bulk = None
        for name in ("panic_close_all", "close_all_positions", "close_all"):
            fn = getattr(ex, name, None)
            if callable(fn):
                bulk = fn
                break
        if bulk is not None and targets:
            try:
                raw = bulk(list(targets))
                raw_list = list(raw) if isinstance(raw, (list, tuple)) else [raw]
                for pos, res in zip(targets, raw_list):
                    ok = _result_ok(res)
                    ticket = pos.get("ticket", pos.get("id"))
                    results.append({"ticket": ticket, "ok": ok,
                                    "executor_result": res})
                    if ok:
                        closed.append(ticket)
            except Exception:
                bulk = None  # fall through to per-position closes
        if bulk is None:
            for pos in targets:
                ticket = pos.get("ticket", pos.get("id"))
                if ticket is None:
                    continue
                res = self.close(ticket)
                results.append(res)
                if res.get("ok"):
                    closed.append(ticket)
        ok_all = len(closed) == len([p for p in targets
                                      if p.get("ticket", p.get("id")) is not None])
        out = {"ok": bool(ok_all), "closed": closed, "results": results,
               "count": len(closed),
               "reason": "ok" if ok_all else "部分持仓平仓失败"}
        _audit(self.audit, "fill" if ok_all else "reject",
               f"manual close_all: {len(closed)} closed", payload=dict(out))
        return out

    # -- modify (tighten-only) ------------------------------------------------

    def modify(self, ticket: Any, sl_price: Optional[float] = None,
               tp_price: Optional[float] = None,
               positions: Optional[List[dict]] = None) -> Dict[str, Any]:
        """Modify SL/TP. The stop may only tighten (or move to break-even
        / into profit): a worse-than-current SL is rejected, and removing
        the SL is rejected outright."""
        def reject(reason: str, **extra: Any) -> Dict[str, Any]:
            out = {"ok": False, "reason": reason, "ticket": ticket, **extra}
            _audit(self.audit, "reject", reason, payload=dict(out))
            return out

        if ticket is None or str(ticket) == "":
            return reject("拒绝：改单必须提供持仓 ticket")
        if sl_price is None and tp_price is None:
            return reject("拒绝：没有要修改的止损/止盈")

        new_sl = _f(sl_price) if sl_price is not None else None
        if sl_price is not None and (new_sl is None or new_sl <= 0):
            return reject("拒绝：止损不可移除，止损价必须为正数")
        new_tp = _f(tp_price) if tp_price is not None else None
        if tp_price is not None and (new_tp is None or new_tp < 0):
            return reject("拒绝：止盈价无效")

        position = self._find_position(ticket, positions)
        if position is None:
            return reject(
                f"拒绝：找不到 ticket={ticket} 的持仓，无法校验改单是否放大风险")

        direction = _normalise_action(position.get(
            "action", position.get("type", position.get("direction"))))
        entry = _f(position.get("entry_price",
                                position.get("open_price",
                                             position.get("price_open"))))
        cur_sl = _f(position.get("sl_price", position.get("sl")))
        cur_tp = _f(position.get("tp_price", position.get("tp")))
        symbol = str(position.get("symbol", self.default_symbol)).upper()
        magic = position.get("magic", self.magic)
        try:
            magic = int(magic)
        except (TypeError, ValueError):
            magic = self.magic

        if new_sl is not None:
            if direction is None:
                return reject("拒绝：持仓方向未知，无法校验改单是否放大风险")
            if cur_sl is not None and cur_sl > 0:
                # Monotonic rule: the new stop must be at least as tight
                # as the current one — the original risk distance can
                # never grow.
                if direction == 1 and new_sl < cur_sl - 1e-9:
                    return reject(
                        f"拒绝：买入止损只能上移收紧，不能下移放大风险"
                        f"（原止损 {cur_sl}，新止损 {new_sl}）")
                if direction == -1 and new_sl > cur_sl + 1e-9:
                    return reject(
                        f"拒绝：卖出止损只能下移收紧，不能上移放大风险"
                        f"（原止损 {cur_sl}，新止损 {new_sl}）")
            elif entry is not None:
                # No existing SL (should not happen under the hard-SL
                # rule): any correctly-sided stop is a tightening.
                if direction == 1 and new_sl >= entry:
                    return reject("拒绝：买入止损必须低于开仓价")
                if direction == -1 and new_sl <= entry:
                    return reject("拒绝：卖出止损必须高于开仓价")
            else:
                return reject("拒绝：持仓缺少开仓价与原止损，无法校验改单")

        final_sl = new_sl if new_sl is not None else cur_sl
        if final_sl is None or final_sl <= 0:
            return reject("拒绝：改单必须保留有效硬止损")
        final_tp = new_tp if new_tp is not None else cur_tp
        try:
            result = self._modify(ticket, final_sl, final_tp, symbol, magic)
        except Exception as exc:
            return reject(f"改单失败：执行器异常：{exc}")
        ok = _result_ok(result)
        out = {"ok": ok,
               "reason": "ok" if ok else _result_reason(result, "执行器拒绝改单"),
               "ticket": ticket, "sl_price": final_sl, "tp_price": final_tp,
               "symbol": symbol, "magic": magic, "executor_result": result}
        _audit(self.audit, "order" if ok else "reject",
               f"manual modify ticket={ticket} sl={final_sl} tp={final_tp}",
               symbol=symbol, magic=magic, payload=dict(out))
        return out


# ---------------------------------------------------------------------------
# PendingQueue — semi-auto confirmation queue
# ---------------------------------------------------------------------------

class PendingQueue:
    """Signals waiting for the user's explicit approval (mode ``semi``).

    Entries expire after ``ttl_seconds`` (default 120 s): an expired
    signal can never be approved and executed late. ``approve`` runs
    the stored signal through the bound ManualTrader exactly once —
    the full risk-checked path, no shortcut. ``reject`` discards the
    signal; a rejected signal never executes.
    """

    def __init__(self, trader: Optional[ManualTrader] = None,
                 ttl_seconds: float = DEFAULT_TTL_SECONDS,
                 audit: Any = None) -> None:
        self._trader = trader
        self.ttl_seconds = float(ttl_seconds)
        self.audit = audit if audit is not None else _get_shared_audit()
        self._items: Dict[int, Dict[str, Any]] = {}
        self._next_id = 1
        self._lock = threading.Lock()

    # -- wiring -------------------------------------------------------------

    @property
    def trader(self) -> Optional[ManualTrader]:
        return self._trader

    def set_trader(self, trader: Optional[ManualTrader]) -> None:
        self._trader = trader

    # -- internals ------------------------------------------------------------

    def _purge_locked(self) -> None:
        now = time.time()
        for entry in self._items.values():
            if entry["status"] == "pending" and now > entry["expires_at"]:
                entry["status"] = "expired"
                _audit(self.audit, "system",
                       f"pending signal #{entry['id']} expired unexecuted",
                       payload={"id": entry["id"]})

    @staticmethod
    def _public(entry: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": entry["id"],
            "signal": dict(entry["signal"]),
            "status": entry["status"],
            "created_at": entry["created_at"],
            "expires_at": entry["expires_at"],
            "remaining_seconds": max(0.0, entry["expires_at"] - time.time())
            if entry["status"] == "pending" else 0.0,
            "result": entry.get("result"),
        }

    # -- queue operations ------------------------------------------------------

    def enqueue(self, signal_dict: Dict[str, Any]) -> int:
        """Store a signal for user confirmation; returns its queue id."""
        with self._lock:
            self._purge_locked()
            pid = self._next_id
            self._next_id += 1
            now = time.time()
            self._items[pid] = {
                "id": pid,
                "signal": dict(signal_dict or {}),
                "status": "pending",
                "created_at": now,
                "expires_at": now + self.ttl_seconds,
                "result": None,
            }
        _audit(self.audit, "signal",
               f"semi-auto signal queued #{pid} awaiting user approval",
               symbol=(signal_dict or {}).get("symbol"),
               magic=(signal_dict or {}).get("magic"),
               payload={"id": pid, "signal": dict(signal_dict or {})})
        return pid

    def list_pending(self) -> List[Dict[str, Any]]:
        """Non-expired, still-undecided entries, oldest first."""
        with self._lock:
            self._purge_locked()
            return [self._public(e) for e in self._items.values()
                    if e["status"] == "pending"]

    def get(self, pid: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            self._purge_locked()
            entry = self._items.get(self._key(pid))
            return self._public(entry) if entry is not None else None

    @staticmethod
    def _key(pid: Any) -> Optional[int]:
        try:
            return int(pid)
        except (TypeError, ValueError):
            return None

    def approve(self, pid: Any) -> Dict[str, Any]:
        """Execute the stored signal once, through ManualTrader's
        risk-checked market_order path."""
        key = self._key(pid)
        with self._lock:
            self._purge_locked()
            entry = self._items.get(key) if key is not None else None
            if entry is None:
                return {"ok": False, "id": pid,
                        "reason": "拒绝：待确认信号不存在"}
            if entry["status"] == "expired":
                return {"ok": False, "id": entry["id"],
                        "reason": "拒绝：信号已过期，不能执行过期信号"}
            if entry["status"] != "pending":
                return {"ok": False, "id": entry["id"],
                        "reason": f"拒绝：信号已处理（状态 {entry['status']}），不会重复执行"}
            trader = self._trader
            signal = dict(entry["signal"])
            if trader is None:
                return {"ok": False, "id": entry["id"],
                        "reason": "拒绝：待确认队列未绑定执行器（ManualTrader），信号保留待处理"}
            # Mark before executing so a double-approve can never send twice.
            entry["status"] = "executing"

        action = signal.get("action") or signal.get("side")
        if action is None:
            raw = signal.get("signal")
            if isinstance(raw, (int, float)) and raw != 0:
                action = "buy" if raw > 0 else "sell"
        try:
            result = trader.market_order(
                symbol=signal.get("symbol"),
                action=action,
                lot=signal.get("lot", signal.get("volume")),
                sl_price=signal.get("sl_price", signal.get("sl")),
                tp_price=signal.get("tp_price", signal.get("tp")),
                price=signal.get("price", signal.get("entry_price",
                                                     signal.get("close"))),
            )
        except Exception as exc:  # trader should not raise; never wedge the queue
            result = {"ok": False, "reason": f"执行异常：{exc}"}
        with self._lock:
            entry["status"] = "executed" if result.get("ok") \
                else "execution_rejected"
            entry["result"] = result
        _audit(self.audit, "order" if result.get("ok") else "reject",
               f"semi-auto signal #{entry['id']} approved by user -> "
               f"{'executed' if result.get('ok') else 'rejected by risk gate'}",
               symbol=signal.get("symbol"), magic=signal.get("magic"),
               payload={"id": entry["id"], "result": result})
        return {"ok": bool(result.get("ok")), "id": entry["id"],
                "reason": result.get("reason", ""), "result": result}

    def reject(self, pid: Any) -> Dict[str, Any]:
        """Discard a queued signal. A rejected signal never executes."""
        key = self._key(pid)
        with self._lock:
            self._purge_locked()
            entry = self._items.get(key) if key is not None else None
            if entry is None:
                return {"ok": False, "id": pid,
                        "reason": "拒绝：待确认信号不存在"}
            if entry["status"] != "pending":
                return {"ok": False, "id": entry["id"],
                        "reason": f"拒绝：信号已处理（状态 {entry['status']}）"}
            entry["status"] = "rejected"
        _audit(self.audit, "reject",
               f"semi-auto signal #{entry['id']} rejected by user, discarded",
               payload={"id": entry["id"]})
        return {"ok": True, "id": entry["id"], "reason": "ok",
                "status": "rejected"}

    def __len__(self) -> int:
        return len(self.list_pending())


__all__ = ["ManualTrader", "PendingQueue", "HARD_MAX_LOT", "DEFAULT_LOT",
           "DEFAULT_TTL_SECONDS"]
