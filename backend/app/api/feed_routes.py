"""Historical bar-feed routes with honest optional auto-loop wiring.

Plain handlers mirror the sibling ``*_routes.py`` modules and therefore work
without FastAPI.  When a :class:`~app.core.bar_feed.BarFeed` is injected, the
replay worker calls its subscribers and optional sink.  The sink is normally
``AiAutoLoop.on_closed_bar`` (via :func:`set_auto_loop`), but no loop is
invented: status explicitly reports ``wired: false`` until a sink is set.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import parse_qs

try:  # package import when backend is on sys.path as ``app``
    from ..core.bar_feed import BarFeed
except Exception:  # pragma: no cover - fallback for direct package loading
    try:
        from app.core.bar_feed import BarFeed  # type: ignore
    except Exception:
        try:
            from backend.app.core.bar_feed import BarFeed  # type: ignore
        except Exception:
            BarFeed = None  # type: ignore[assignment]

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    "feed_status",
    "replay_start",
    "replay_stop",
    "set_feed",
    "set_sink",
    "set_auto_loop",
    "get_feed_instance",
    "get_feed",
    "set_replay_sink",
    "feed_replay_start",
    "feed_replay_stop",
    "reset_state",
    "UNAVAILABLE_REASON",
]

UNAVAILABLE_REASON = "bar feed unavailable (bar_feed module failed to load)"
_STATE: Dict[str, Any] = {"feed": None, "sink": None}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unavailable() -> Dict[str, Any]:
    return {"ok": False, "error": UNAVAILABLE_REASON,
            "reason": UNAVAILABLE_REASON}


def set_feed(feed: Any) -> Any:
    """Inject a feed instance for tests or application wiring."""
    _STATE["feed"] = feed
    sink = _STATE.get("sink")
    if feed is not None and sink is not None:
        setter = getattr(feed, "set_sink", None)
        if callable(setter):
            setter(sink)
    return feed


def set_sink(sink: Any) -> Any:
    """Inject the sink receiving ``(symbol, cumulative_df)`` closed bars."""
    _STATE["sink"] = sink
    feed = _STATE.get("feed")
    if feed is not None:
        setter = getattr(feed, "set_sink", None)
        if callable(setter):
            setter(sink)
    return sink


def set_auto_loop(loop: Any) -> Any:
    """Wire an auto loop's ``on_closed_bar`` method, or disconnect it."""
    if loop is None:
        return set_sink(None)
    sink = getattr(loop, "on_closed_bar", None)
    if not callable(sink):
        raise TypeError("auto loop must expose callable on_closed_bar")
    return set_sink(sink)


# Convenient aliases for callers using the terminology of auto_routes.
set_loop = set_auto_loop


def get_feed_instance() -> Any:
    if _STATE.get("feed") is not None:
        return _STATE["feed"]
    if BarFeed is None:
        return None
    try:
        _STATE["feed"] = BarFeed(sink=_STATE.get("sink"))
    except Exception:
        return None
    return _STATE["feed"]


get_feed = get_feed_instance
set_replay_sink = set_sink


def reset_state() -> None:
    feed = _STATE.get("feed")
    if feed is not None:
        stop = getattr(feed, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception:
                pass
    _STATE["feed"] = None
    _STATE["sink"] = None


def _feed_or_none() -> Any:
    try:
        return get_feed_instance()
    except Exception:
        return None


def _wired(feed: Any) -> bool:
    if feed is None:
        return False
    sink = getattr(feed, "sink", None)
    if sink is not None:
        return True
    status = getattr(feed, "status", None)
    if callable(status):
        try:
            return bool(status().get("wired", False))
        except Exception:
            pass
    return False


def _status_response(feed: Any) -> Dict[str, Any]:
    if feed is None:
        return _unavailable()
    try:
        status = feed.status() if callable(getattr(feed, "status", None)) else {}
    except Exception as exc:
        reason = f"feed status failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    wired = _wired(feed)
    status = dict(status or {})
    status["wired"] = wired
    if not wired:
        status.setdefault("not_wired_reason", "no replay sink injected")
    return {"ok": True, "wired": wired, "status": status,
            "checked_at": _now_iso()}


def feed_status(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /feed/status — replay state and whether an auto sink is wired."""
    return _status_response(_feed_or_none())


def _parse_speed(value: Any) -> float:
    try:
        speed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("speed must be a non-negative number") from exc
    if not math.isfinite(speed) or speed < 0:
        raise ValueError("speed must be a non-negative number")
    return speed


def replay_start(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /feed/replay/start — launch a CSV replay worker."""
    payload = dict(payload or {})
    csv_path = str(payload.get("csv_path") or "").strip()
    if not csv_path:
        reason = "csv_path is required"
        return {"ok": False, "error": reason, "reason": reason}
    symbol = str(payload.get("symbol") or "XAUUSD").strip().upper()
    timeframe = str(payload.get("timeframe") or "M5").strip()
    try:
        speed = _parse_speed(payload.get("speed", 1.0))
    except ValueError as exc:
        reason = str(exc)
        return {"ok": False, "error": reason, "reason": reason}
    feed = _feed_or_none()
    if feed is None:
        return _unavailable()
    try:
        result = feed.start_replay(
            csv_path, symbol=symbol, timeframe=timeframe, speed=speed)
    except Exception as exc:
        reason = f"replay start failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason,
                "wired": _wired(feed)}
    status = dict(result or {})
    status["wired"] = _wired(feed)
    if not status["wired"]:
        status.setdefault("not_wired_reason", "no replay sink injected")
    return {"ok": True, "wired": status["wired"], "status": status,
            "checked_at": _now_iso()}


def replay_stop(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /feed/replay/stop — request a cooperative replay stop."""
    feed = _feed_or_none()
    if feed is None:
        return _unavailable()
    try:
        result = feed.stop()
    except Exception as exc:
        reason = f"replay stop failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    status = dict(result or {})
    status["wired"] = _wired(feed)
    return {"ok": True, "stopped": True, "wired": status["wired"],
            "status": status, "checked_at": _now_iso()}


feed_replay_start = replay_start
feed_replay_stop = replay_stop


status_route = feed_status
start_route = replay_start
stop_route = replay_stop

HANDLERS = {
    ("GET", "/feed/status"): feed_status,
    ("POST", "/feed/replay/start"): replay_start,
    ("POST", "/feed/replay/stop"): replay_stop,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    """Framework-free dispatch used by tests and small gateway processes."""
    method = str(method or "").upper()
    raw_path, _, query = str(path or "").partition("?")
    normalized = "/" + raw_path.strip("/")
    merged: Dict[str, Any] = {}
    if query:
        for key, values in parse_qs(query).items():
            if values:
                merged[key] = values[0]
    if payload:
        merged.update(payload)
    handler = HANDLERS.get((method, normalized))
    if handler is None:
        return {"ok": False, "error": f"no route for {method} {normalized}"}
    return handler(merged or None)


router = None

try:  # pragma: no cover - fastapi is optional in this project
    from fastapi import APIRouter, Body

    router = APIRouter()

    @router.get("/feed/status")
    def _api_feed_status():
        return feed_status()

    @router.post("/feed/replay/start")
    def _api_replay_start(payload: dict = Body(default={})):  # type: ignore[misc]
        return replay_start(payload)

    @router.post("/feed/replay/stop")
    def _api_replay_stop():
        return replay_stop()

except Exception:  # fastapi unavailable — plain handlers remain usable
    router = None


def register_routes(app: Any) -> bool:
    """Include the optional FastAPI router on ``app`` when available."""
    if router is None or app is None:
        return False
    try:
        app.include_router(router)
        return True
    except Exception:
        return False

