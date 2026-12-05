"""Paper (demo) account API layer for the gold-quant backend (package #63).

Fronts the built-in paper account engine
(:mod:`app.core.paper_account`) so the app can run the full
auto / semi-auto / manual feature set without any MT5 connection:

- ``GET  /paper/account``    virtual account snapshot (balance/equity/…)
- ``GET  /paper/positions``  open paper positions
- ``POST /paper/reset``      restore the starting balance; the body
  must carry ``{"confirm": true}`` or the reset is refused
- ``POST /paper/price``      feed one price ``{"symbol", "bid", "ask"}``:
  marks the book to market and runs the SL/TP auto-close engine,
  returning any trades it closed (this drives the demo loop)

Like ``routes.py`` / ``gateway_routes.py``, the route logic lives in
plain module-level functions so it is unit-testable without fastapi
installed; when fastapi *is* available an ``APIRouter`` is built at the
bottom and re-exported as ``router``.

The engine import is guarded: if ``paper_account`` cannot be imported,
this module still loads and every handler honestly returns
``ok: False`` with the reason — no fake account data anywhere.
"""

from __future__ import annotations

import math

from datetime import datetime, timezone
from typing import Any, Dict, Optional

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    # plain handlers
    "paper_account_info",
    "paper_positions",
    "paper_reset",
    "paper_price",
    # state / injection (used by app.main / tests)
    "set_paper_account",
    "get_paper_account_instance",
    "reset_state",
    "UNAVAILABLE_REASON",
    # aliases
    "account_route",
    "positions_route",
    "reset_route",
    "price_route",
]

# ---------------------------------------------------------------------------
# Guarded engine import — the module must load even if the engine is
# missing or broken.
# ---------------------------------------------------------------------------

try:  # package import (backend on sys.path as `app`)
    from ..core.paper_account import PaperAccount, get_paper_account
except Exception:  # pragma: no cover - fallback import shapes
    try:
        from app.core.paper_account import PaperAccount, get_paper_account  # type: ignore
    except Exception:
        PaperAccount = None  # type: ignore[assignment]
        get_paper_account = None  # type: ignore[assignment]

UNAVAILABLE_REASON = (
    "paper account engine unavailable "
    "(模拟盘引擎不可用：app.core.paper_account 未能加载)"
)


# ---------------------------------------------------------------------------
# Module state: an injectable account instance (tests / app wiring).
# When nothing is injected, the engine's shared singleton is used.
# ---------------------------------------------------------------------------

_STATE: Dict[str, Any] = {"account": None}


def set_paper_account(account: Any) -> None:
    """Inject the PaperAccount instance used by the handlers."""
    _STATE["account"] = account


def get_paper_account_instance() -> Any:
    if _STATE.get("account") is not None:
        return _STATE["account"]
    if get_paper_account is not None:
        return get_paper_account()
    return None


def reset_state() -> None:
    _STATE["account"] = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unavailable() -> Dict[str, Any]:
    return {"ok": False, "error": UNAVAILABLE_REASON, "reason": UNAVAILABLE_REASON}


def _account_or_none() -> Any:
    try:
        return get_paper_account_instance()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Plain handlers
# ---------------------------------------------------------------------------

def paper_account_info(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /paper/account — virtual account snapshot."""
    account = _account_or_none()
    if account is None:
        return _unavailable()
    try:
        snapshot = account.get_account()
    except Exception as exc:
        reason = f"paper account read failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return {"ok": True, "account": snapshot, "checked_at": _now_iso()}


def paper_positions(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /paper/positions — open paper positions."""
    account = _account_or_none()
    if account is None:
        return _unavailable()
    try:
        positions = account.get_positions()
    except Exception as exc:
        reason = f"paper positions read failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return {"ok": True, "positions": positions, "count": len(positions),
            "checked_at": _now_iso()}


def paper_reset(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /paper/reset — restore start balance; requires confirm:true."""
    payload = payload or {}
    if payload.get("confirm") is not True:
        reason = "reset refused: body must carry {\"confirm\": true} (重置需要确认)"
        return {"ok": False, "error": reason, "reason": reason}
    account = _account_or_none()
    if account is None:
        return _unavailable()
    try:
        result = account.reset()
    except Exception as exc:
        reason = f"paper reset failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    result = dict(result)
    result.setdefault("ok", True)
    result["checked_at"] = _now_iso()
    return result


def paper_price(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /paper/price — feed {symbol, bid, ask}; mark + run SL/TP engine.

    The mid price drives marking and the SL/TP check, so a demo loop can
    stream quotes here and watch positions auto-close on their stops.
    """
    payload = payload or {}
    symbol = str(payload.get("symbol") or "").strip().upper()
    if not symbol:
        reason = "symbol is required (缺少品种)"
        return {"ok": False, "error": reason, "reason": reason}
    try:
        bid = float(payload.get("bid"))
        ask = float(payload.get("ask"))
    except (TypeError, ValueError):
        reason = "bid and ask must be numbers (价格必须是数字)"
        return {"ok": False, "error": reason, "reason": reason}
    if not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask <= 0 or ask < bid:
        reason = "invalid quote: need 0 < bid <= ask (报价不合法)"
        return {"ok": False, "error": reason, "reason": reason}

    account = _account_or_none()
    if account is None:
        return _unavailable()
    mid = (bid + ask) / 2.0
    try:
        closed = account.check_sltp({symbol: mid})
        snapshot = account.get_account()
    except Exception as exc:
        reason = f"paper price feed failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return {
        "ok": True,
        "symbol": symbol,
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "closed": closed,
        "closed_count": len(closed),
        "account": snapshot,
        "checked_at": _now_iso(),
    }


# ---------------------------------------------------------------------------
# Aliases (discoverability for other packages / tests)
# ---------------------------------------------------------------------------

account_route = paper_account_info
positions_route = paper_positions
reset_route = paper_reset
price_route = paper_price


# ---------------------------------------------------------------------------
# Framework-free dispatch (so handlers are reachable without fastapi)
# ---------------------------------------------------------------------------

HANDLERS = {
    ("GET", "/paper/account"): paper_account_info,
    ("GET", "/paper/positions"): paper_positions,
    ("POST", "/paper/reset"): paper_reset,
    ("POST", "/paper/price"): paper_price,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    """Route a (method, path, payload) triple to the plain handlers."""
    method = method.upper()
    path = "/" + path.strip("/")
    fn = HANDLERS.get((method, path))
    if fn is not None:
        return fn(payload)
    return {"ok": False, "error": "no route for %s %s" % (method, path)}


# ---------------------------------------------------------------------------
# FastAPI router (only when fastapi is installed)
# ---------------------------------------------------------------------------

router = None

try:  # pragma: no cover - exercised only in environments with fastapi
    from fastapi import APIRouter, Body

    router = APIRouter()

    @router.get("/paper/account")
    def _api_paper_account():
        return paper_account_info()

    @router.get("/paper/positions")
    def _api_paper_positions():
        return paper_positions()

    @router.post("/paper/reset")
    def _api_paper_reset(payload: dict = Body(default={})):
        return paper_reset(payload)

    @router.post("/paper/price")
    def _api_paper_price(payload: dict = Body(default={})):
        return paper_price(payload)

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
