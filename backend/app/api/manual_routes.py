"""Manual / semi-auto trading API layer for gold-quant-app (package #64).

Fronts package #64's core (``app.core.trading_mode`` +
``app.core.manual_trader``) for the frontend manual-trading desk
(package #65):

- ``POST /manual/order``                    manual market order
  ``{symbol, action, lot, sl_price, tp_price, price}``
- ``POST /manual/close``                    close one position ``{ticket}``
- ``POST /manual/close-all``                close every open position
- ``POST /manual/modify``                   tighten-only SL/TP modify
  ``{ticket, sl_price, tp_price}``
- ``GET  /manual/pending``                  semi-auto signals awaiting
  the user's confirmation
- ``POST /manual/pending/{id}/approve``     approve -> execute once,
  through the full risk-checked path
- ``POST /manual/pending/{id}/reject``      reject -> never executes
- ``GET  /manual/mode`` / ``POST /manual/mode``
  trading mode: ``auto`` | ``semi`` | ``manual``

Like ``routes.py`` / ``ai_routes.py``, the route logic lives in plain
module-level functions so it is unit-testable without fastapi
installed; when fastapi *is* available an ``APIRouter`` is built at the
bottom and re-exported as ``router``.

Wiring: app wiring injects the trader / queue via
:func:`set_manual_trader` / :func:`set_pending_queue` (tests inject
fakes the same way). When nothing is wired, the trading handlers
honestly return ``ok: False`` with "manual trading not wired yet" —
there is no fake success anywhere in this module. The mode handlers
read/write ``app.core.trading_mode`` module state and work regardless.

Safety posture (unchanged by this layer): every order — manual,
semi-auto approved, or automatic — still passes the RiskManager gate
inside ManualTrader / AutoTrader: hard stop-loss mandatory, lot hard
cap 0.03, daily-loss halt. This layer adds no bypass.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    # plain handlers
    "place_order",
    "close_order",
    "close_all_orders",
    "modify_order",
    "list_pending",
    "approve_pending",
    "reject_pending",
    "get_mode",
    "set_mode",
    # state / wiring (used by app.main / tests)
    "set_manual_trader",
    "set_pending_queue",
    "get_manual_trader",
    "get_pending_queue",
    "reset_state",
    "NOT_WIRED_REASON",
    # aliases
    "order_route",
    "close_route",
    "close_all_route",
    "modify_route",
    "pending_route",
    "approve_route",
    "reject_route",
    "get_mode_route",
    "set_mode_route",
]

NOT_WIRED_REASON = "manual trading not wired yet （手动交易尚未接线）"


# ---------------------------------------------------------------------------
# Module state: injected trader / queue
# ---------------------------------------------------------------------------

_INJECTED: Dict[str, Any] = {"trader": None, "queue": None}


def set_manual_trader(trader: Any) -> None:
    """Inject the ManualTrader used by the order handlers.

    If a queue is already wired (or gets wired later) without a trader,
    it is bound to this trader so semi-auto approvals can execute.
    """
    _INJECTED["trader"] = trader
    queue = _INJECTED.get("queue")
    if queue is not None and trader is not None:
        try:
            if getattr(queue, "trader", None) is None:
                queue.set_trader(trader)
        except Exception:
            pass


def set_pending_queue(queue: Any) -> None:
    """Inject the semi-auto PendingQueue used by the pending handlers."""
    _INJECTED["queue"] = queue
    from ..core.auto_trader import set_pending_queue as attach_queue
    attach_queue(queue)
    trader = _INJECTED.get("trader")
    if queue is not None and trader is not None:
        try:
            if getattr(queue, "trader", None) is None:
                queue.set_trader(trader)
        except Exception:
            pass


def get_manual_trader() -> Any:
    return _INJECTED.get("trader")


def get_pending_queue() -> Any:
    queue = _INJECTED.get("queue")
    if queue is None and _INJECTED.get("trader") is not None:
        # A trader with no explicit queue still gets a working semi-auto
        # queue bound to it, created lazily from the core class.
        core = _load_manual_trader_module()
        cls = getattr(core, "PendingQueue", None) if core is not None else None
        if cls is not None:
            try:
                queue = cls(trader=_INJECTED["trader"])
                set_pending_queue(queue)
            except Exception:
                queue = None
    return queue


def reset_state() -> None:
    _INJECTED["trader"] = None
    set_pending_queue(None)


# ---------------------------------------------------------------------------
# Guarded core imports (this module must always load)
# ---------------------------------------------------------------------------

def _try_import(path: str):
    try:
        import importlib

        return importlib.import_module(path)
    except Exception:
        return None


def _load_trading_mode_module():
    # Relative import first: guarantees the SAME module instance (and
    # therefore the same mode state) as the rest of this package family
    # — AutoTrader's gate reads core.trading_mode relatively too.
    try:
        from ..core import trading_mode

        return trading_mode
    except Exception:
        pass
    mod = _try_import("app.core.trading_mode")
    if mod is None:
        mod = _try_import("backend.app.core.trading_mode")
    return mod


def _load_manual_trader_module():
    try:
        from ..core import manual_trader

        return manual_trader
    except Exception:
        pass
    mod = _try_import("app.core.manual_trader")
    if mod is None:
        mod = _try_import("backend.app.core.manual_trader")
    return mod


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_safe(obj: Any) -> Any:
    """Recursively convert obj into plain JSON-serialisable values."""
    from dataclasses import asdict, is_dataclass

    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return None
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    if is_dataclass(obj) and not isinstance(obj, type):
        return _json_safe(asdict(obj))
    item = getattr(obj, "item", None)
    if callable(item):
        try:
            return _json_safe(item())
        except Exception:
            pass
    if isinstance(obj, datetime):
        return obj.isoformat()
    isoformat = getattr(obj, "isoformat", None)
    if callable(isoformat):
        try:
            return isoformat()
        except Exception:
            pass
    return str(obj)


def _not_wired(what: str = "trader") -> Dict[str, Any]:
    return {"ok": False, "error": NOT_WIRED_REASON,
            "reason": NOT_WIRED_REASON, "missing": what}


def _first(payload: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        val = payload.get(key)
        if val is not None:
            return val
    return None


# ---------------------------------------------------------------------------
# Order handlers
# ---------------------------------------------------------------------------

def place_order(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /manual/order — manual market order (hard SL mandatory)."""
    trader = get_manual_trader()
    if trader is None:
        return _not_wired("trader")
    payload = dict(payload or {})
    try:
        result = trader.market_order(
            symbol=_first(payload, "symbol"),
            action=_first(payload, "action", "side", "direction"),
            lot=_first(payload, "lot", "volume"),
            sl_price=_first(payload, "sl_price", "sl"),
            tp_price=_first(payload, "tp_price", "tp"),
            price=_first(payload, "price", "entry_price"),
        )
    except Exception as exc:
        reason = f"manual order failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe(dict(result))


def close_order(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /manual/close — close one position by ticket."""
    trader = get_manual_trader()
    if trader is None:
        return _not_wired("trader")
    payload = dict(payload or {})
    ticket = _first(payload, "ticket", "id", "position")
    if ticket is None:
        return {"ok": False, "error": "payload must include 'ticket'",
                "reason": "payload must include 'ticket'"}
    try:
        result = trader.close(ticket)
    except Exception as exc:
        reason = f"manual close failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe(dict(result))


def close_all_orders(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /manual/close-all — close every open position."""
    trader = get_manual_trader()
    if trader is None:
        return _not_wired("trader")
    payload = dict(payload or {})
    positions = payload.get("positions")
    try:
        result = trader.close_all(positions)
    except Exception as exc:
        reason = f"manual close-all failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe(dict(result))


def modify_order(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /manual/modify — tighten-only SL/TP modify."""
    trader = get_manual_trader()
    if trader is None:
        return _not_wired("trader")
    payload = dict(payload or {})
    ticket = _first(payload, "ticket", "id", "position")
    if ticket is None:
        return {"ok": False, "error": "payload must include 'ticket'",
                "reason": "payload must include 'ticket'"}
    try:
        result = trader.modify(
            ticket,
            sl_price=_first(payload, "sl_price", "sl"),
            tp_price=_first(payload, "tp_price", "tp"),
            positions=payload.get("positions"),
        )
    except Exception as exc:
        reason = f"manual modify failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe(dict(result))


# ---------------------------------------------------------------------------
# Semi-auto pending queue handlers
# ---------------------------------------------------------------------------

def list_pending(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /manual/pending — signals awaiting user confirmation."""
    queue = get_pending_queue()
    if queue is None:
        return _not_wired("queue")
    try:
        pending = queue.list_pending()
    except Exception as exc:
        reason = f"list pending failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe({"ok": True, "count": len(pending),
                       "pending": pending, "server_time": _now_iso()})


def approve_pending(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /manual/pending/{id}/approve — execute the queued signal
    once, through the risk-checked path."""
    queue = get_pending_queue()
    if queue is None:
        return _not_wired("queue")
    payload = dict(payload or {})
    pid = _first(payload, "id", "pending_id")
    if pid is None:
        return {"ok": False, "error": "payload must include 'id'",
                "reason": "payload must include 'id'"}
    try:
        result = queue.approve(pid)
    except Exception as exc:
        reason = f"approve pending failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe(dict(result))


def reject_pending(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /manual/pending/{id}/reject — discard the queued signal;
    it never executes."""
    queue = get_pending_queue()
    if queue is None:
        return _not_wired("queue")
    payload = dict(payload or {})
    pid = _first(payload, "id", "pending_id")
    if pid is None:
        return {"ok": False, "error": "payload must include 'id'",
                "reason": "payload must include 'id'"}
    try:
        result = queue.reject(pid)
    except Exception as exc:
        reason = f"reject pending failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe(dict(result))


# ---------------------------------------------------------------------------
# Trading mode handlers (state lives in app.core.trading_mode)
# ---------------------------------------------------------------------------

def get_mode(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /manual/mode — current trading mode."""
    mod = _load_trading_mode_module()
    if mod is None:
        reason = "trading_mode module unavailable (app.core.trading_mode)"
        return {"ok": False, "error": reason, "reason": reason}
    mode = mod.get_mode()
    modes = list(getattr(mod, "MODES", ("auto", "semi", "manual")))
    return {"ok": True, "mode": mode, "modes": modes}


def set_mode(payload: Optional[Any] = None) -> Dict[str, Any]:
    """POST /manual/mode — set trading mode: auto | semi | manual."""
    mod = _load_trading_mode_module()
    if mod is None:
        reason = "trading_mode module unavailable (app.core.trading_mode)"
        return {"ok": False, "error": reason, "reason": reason}
    if isinstance(payload, str):
        mode = payload
    else:
        payload = dict(payload or {})
        mode = _first(payload, "mode", "trading_mode")
    if mode is None:
        modes = list(getattr(mod, "MODES", ("auto", "semi", "manual")))
        return {"ok": False,
                "error": "payload must include 'mode' (one of %s)"
                         % "|".join(modes),
                "mode": mod.get_mode(), "modes": modes}
    result = mod.set_mode(mode)
    modes = list(getattr(mod, "MODES", ("auto", "semi", "manual")))
    out = {"ok": bool(result.get("ok")), "mode": result.get("mode"),
           "previous": result.get("previous"), "modes": modes,
           "reason": result.get("reason", "")}
    if not out["ok"]:
        out["error"] = out["reason"]
    return out


# ---------------------------------------------------------------------------
# Aliases (discoverability for other packages / tests)
# ---------------------------------------------------------------------------

order_route = place_order
close_route = close_order
close_all_route = close_all_orders
modify_route = modify_order
pending_route = list_pending
approve_route = approve_pending
reject_route = reject_pending
get_mode_route = get_mode
set_mode_route = set_mode


# ---------------------------------------------------------------------------
# Framework-free dispatch (so handlers are reachable without fastapi)
# ---------------------------------------------------------------------------

HANDLERS = {
    ("POST", "/manual/order"): place_order,
    ("POST", "/manual/close"): close_order,
    ("POST", "/manual/close-all"): close_all_orders,
    ("POST", "/manual/modify"): modify_order,
    ("GET", "/manual/pending"): list_pending,
    ("GET", "/manual/mode"): get_mode,
    ("POST", "/manual/mode"): set_mode,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    """Route a (method, path, payload) triple to the plain handlers.

    Handles the parameterised pending paths
    ``/manual/pending/{id}/approve`` and ``/manual/pending/{id}/reject``
    in addition to the static HANDLERS table.
    """
    method = method.upper()
    path = "/" + path.strip("/")
    fn = HANDLERS.get((method, path))
    if fn is not None:
        return fn(payload)
    parts = [p for p in path.split("/") if p]
    if (method == "POST" and len(parts) == 4 and parts[0] == "manual"
            and parts[1] == "pending" and parts[3] in ("approve", "reject")):
        body = dict(payload or {})
        body.setdefault("id", parts[2])
        return approve_pending(body) if parts[3] == "approve" \
            else reject_pending(body)
    return {"ok": False, "error": "no route for %s %s" % (method, path)}


# ---------------------------------------------------------------------------
# FastAPI router (only when fastapi is installed)
# ---------------------------------------------------------------------------

router = None

try:  # pragma: no cover - exercised only in environments with fastapi
    from fastapi import APIRouter, Body

    router = APIRouter()

    @router.post("/manual/order")
    def _api_order(payload: dict = Body(default={})):
        return place_order(payload)

    @router.post("/manual/close")
    def _api_close(payload: dict = Body(default={})):
        return close_order(payload)

    @router.post("/manual/close-all")
    def _api_close_all(payload: dict = Body(default={})):
        return close_all_orders(payload)

    @router.post("/manual/modify")
    def _api_modify(payload: dict = Body(default={})):
        return modify_order(payload)

    @router.get("/manual/pending")
    def _api_pending():
        return list_pending()

    @router.post("/manual/pending/{pending_id}/approve")
    def _api_approve(pending_id: str):
        return approve_pending({"id": pending_id})

    @router.post("/manual/pending/{pending_id}/reject")
    def _api_reject(pending_id: str):
        return reject_pending({"id": pending_id})

    @router.get("/manual/mode")
    def _api_get_mode():
        return get_mode()

    @router.post("/manual/mode")
    def _api_set_mode(payload: dict = Body(default={})):
        return set_mode(payload)

except Exception:  # fastapi not installed — plain handlers above still work
    router = None


def register_routes(app: Any) -> bool:
    """Include the APIRouter on a FastAPI app when available."""
    if router is None or app is None:
        return False
    try:
        app.include_router(router)
        return True
    except Exception:
        return False
