"""Framework-free dual quote handlers plus optional FastAPI routes."""

from __future__ import annotations

import inspect
import math
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

try:
    from ..core.quotes import SpotPoller
except Exception:  # pragma: no cover - alternate package import path
    from app.core.quotes import SpotPoller  # type: ignore

_STATE: Dict[str, Any] = {"spot_poller": None, "gateway_client": None}


def set_spot_poller(poller: Any) -> Any:
    _STATE["spot_poller"] = poller
    return poller


def get_spot_poller() -> SpotPoller:
    poller = _STATE.get("spot_poller")
    if poller is None:
        poller = SpotPoller()
        _STATE["spot_poller"] = poller
    return poller


def set_gateway_client(client: Any) -> Any:
    _STATE["gateway_client"] = client
    return client


def reset_state() -> None:
    poller = _STATE.get("spot_poller")
    if poller is not None:
        stop = getattr(poller, "stop", None)
        if callable(stop):
            stop()
    _STATE["spot_poller"] = None
    _STATE["gateway_client"] = None


def _gateway_client() -> Any:
    client = _STATE.get("gateway_client")
    if client is not None:
        return client
    try:
        from . import gateway_routes
        return gateway_routes.get_gateway_client()
    except Exception:
        return None


def _call_tick(fn: Callable[..., Any]) -> Any:
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn("XAUUSD")
    try:
        signature.bind("XAUUSD")
    except TypeError:
        signature.bind()
        return fn()
    return fn("XAUUSD")


def _mapping(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    if value is None:
        return {}
    asdict = getattr(value, "_asdict", None)
    if callable(asdict):
        try:
            result = asdict()
            return result if isinstance(result, dict) else {}
        except Exception:
            return {}
    try:
        return vars(value)
    except TypeError:
        return {}


def _timestamp_iso(value: Any) -> Optional[str]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            timestamp = float(value)
            if not math.isfinite(timestamp):
                return None
            if timestamp > 1e12:
                timestamp /= 1000.0
            return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _offline_broker() -> Dict[str, Any]:
    return {"live": False, "reason": "gateway_offline"}


def spot_quote(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /quotes/spot — last good public spot quote and honest age."""
    return get_spot_poller().snapshot()


def broker_quote(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /quotes/broker — use only a valid tick returned by the MT5 gateway."""
    client = _gateway_client()
    if client is None:
        return _offline_broker()
    tick = None
    for name in ("get_tick", "get_quote", "quote", "tick"):
        fn = getattr(client, name, None)
        if callable(fn):
            try:
                tick = _mapping(_call_tick(fn))
            except Exception:
                tick = None
            if tick:
                break
    if not tick:
        return _offline_broker()
    nested = tick.get("tick")
    if isinstance(nested, dict):
        tick = {**tick, **nested}
    try:
        bid, ask = float(tick.get("bid")), float(tick.get("ask"))
    except (TypeError, ValueError, OverflowError):
        return _offline_broker()
    if (not math.isfinite(bid) or not math.isfinite(ask)
            or bid <= 0 or ask < bid):
        return _offline_broker()
    label = tick.get("broker_label") or tick.get("server") or tick.get("broker")
    if not label:
        status = getattr(client, "status", None)
        if callable(status):
            try:
                state = _mapping(status())
                account = _mapping(state.get("account"))
                label = account.get("server")
            except Exception:
                label = None
    timestamp = tick.get("updated_at") or tick.get("timestamp")
    if timestamp is None:
        timestamp = tick.get("time_msc", tick.get("time"))
    return {
        "live": True,
        "bid": bid,
        "ask": ask,
        "spread": ask - bid,
        "broker_label": str(label or "MT5 Gateway"),
        "updated_at": _timestamp_iso(timestamp),
    }


def dual_quote(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /quotes/dual — both independent quote sources in one response."""
    return {"spot": spot_quote(), "broker": broker_quote()}


HANDLERS = {
    ("GET", "/quotes/spot"): spot_quote,
    ("GET", "/quotes/broker"): broker_quote,
    ("GET", "/quotes/dual"): dual_quote,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    handler = HANDLERS.get((str(method or "").upper(), "/" + str(path or "").strip("/")))
    if handler is None:
        return {"ok": False, "error": "no route for %s %s" % (method, path)}
    return handler(payload)


def _start_poller() -> None:
    get_spot_poller().start()


def _stop_poller() -> None:
    get_spot_poller().stop()


router = None
try:  # FastAPI remains optional for framework-free callers and tests.
    from fastapi import APIRouter
except ImportError:  # pragma: no cover - environment without FastAPI
    pass
else:
    router = APIRouter()

    @router.get("/quotes/spot")
    def _api_spot_quote():
        return spot_quote()

    @router.get("/quotes/broker")
    def _api_broker_quote():
        return broker_quote()

    @router.get("/quotes/dual")
    def _api_dual_quote():
        return dual_quote()


def register_routes(app: Any) -> bool:
    if router is None or app is None:
        return False
    try:
        app.include_router(router)
        add_handler = getattr(app, "add_event_handler", None)
        if callable(add_handler):
            add_handler("startup", _start_poller)
            add_handler("shutdown", _stop_poller)
        return True
    except Exception:
        return False


__all__ = [
    "router", "register_routes", "dispatch", "HANDLERS", "spot_quote",
    "broker_quote", "dual_quote", "set_spot_poller", "get_spot_poller",
    "set_gateway_client", "reset_state",
]
