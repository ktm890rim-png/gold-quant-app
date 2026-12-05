"""AI 全自动闭环 API 层（Package 67）。

Fronts :mod:`app.core.ai_auto_loop` (``AiAutoLoop``):

- ``POST /auto/start``     启动闭环；body 可带配置覆盖
  （symbols / timeframe / ai_enabled / gate_mode / enabled_strategies /
  max_orders_per_bar / trading_mode_respect）
- ``POST /auto/stop``      停止闭环（停止后喂 bar 只会得到 skipped）
- ``GET  /auto/status``    运行状态：执行器类型、计数器、最近决策流水、
  账户/风控/日志摘要快照
- ``POST /auto/bar``       喂一根已闭合 K 线：``{"symbol", "timeframe"?,
  "bars": [...]}``（或 ``"csv"``，与 ``routes.bars_to_df`` 同契约；
  可选 ``"tick": {"bid", "ask"}``）；也支持
  ``{"frames": {"XAUUSD": {"bars": [...]}, ...}}`` 批量多品种
- ``GET  /auto/decisions`` 决策流水（``?limit=``，默认 50，上限 200）

Like the sibling route modules, the logic lives in plain module-level
functions (unit-testable without fastapi); when fastapi is available an
``APIRouter`` is built at the bottom and re-exported as ``router``.

The loop instance is a module singleton injectable via :func:`set_loop`
(app wiring / tests). If the loop module cannot be loaded, every handler
honestly returns ``ok: False`` with the reason — no fake running state.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import parse_qs

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    # plain handlers
    "auto_start",
    "auto_stop",
    "auto_status",
    "auto_bar",
    "auto_decisions",
    # state / injection (used by app.main / tests)
    "set_loop",
    "get_loop_instance",
    "reset_state",
    "UNAVAILABLE_REASON",
    # aliases
    "start_route",
    "stop_route",
    "status_route",
    "bar_route",
    "decisions_route",
]

UNAVAILABLE_REASON = (
    "ai auto loop unavailable "
    "(AI 全自动闭环不可用：app.core.ai_auto_loop 未能加载)"
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


# ---------------------------------------------------------------------------
# Guarded imports (this module must always load)
# ---------------------------------------------------------------------------

def _try_import(path: str):
    try:
        import importlib

        return importlib.import_module(path)
    except Exception:
        return None


def _loop_cls():
    mod = _try_import("app.core.ai_auto_loop")
    if mod is None:
        mod = _try_import("backend.app.core.ai_auto_loop")
    if mod is not None:
        return getattr(mod, "AiAutoLoop", None)
    return None


def _routes_mod():
    mod = _try_import("app.api.routes")
    if mod is None:
        mod = _try_import("backend.app.api.routes")
    return mod


# ---------------------------------------------------------------------------
# Module state: an injectable loop singleton.
# ---------------------------------------------------------------------------

_STATE: Dict[str, Any] = {"loop": None}


def set_loop(loop: Any) -> None:
    """Inject the AiAutoLoop instance used by the handlers."""
    _STATE["loop"] = loop


def get_loop_instance() -> Any:
    if _STATE.get("loop") is not None:
        return _STATE["loop"]
    cls = _loop_cls()
    if cls is None:
        return None
    try:
        _STATE["loop"] = cls()
    except Exception:
        return None
    return _STATE["loop"]


def reset_state() -> None:
    _STATE["loop"] = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unavailable() -> Dict[str, Any]:
    return {"ok": False, "error": UNAVAILABLE_REASON,
            "reason": UNAVAILABLE_REASON}


def _loop_or_none() -> Any:
    try:
        return get_loop_instance()
    except Exception:
        return None


def _json_safe(obj: Any) -> Any:
    routes = _routes_mod()
    if routes is not None and hasattr(routes, "json_safe"):
        try:
            return routes.json_safe(obj)
        except Exception:
            pass
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


# ---------------------------------------------------------------------------
# Plain handlers
# ---------------------------------------------------------------------------

def auto_start(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /auto/start — start the loop; payload may carry config."""
    loop = _loop_or_none()
    if loop is None:
        return _unavailable()
    payload = dict(payload or {})
    try:
        applied = {}
        configure = getattr(loop, "configure", None)
        if callable(configure) and payload:
            applied = configure(payload).get("applied", {})
        status = loop.start()
    except Exception as exc:
        reason = f"auto loop start failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe({"ok": True, "applied": applied, "status": status,
                       "checked_at": _now_iso()})


def auto_stop(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /auto/stop — stop the loop (bars fed afterwards are skipped)."""
    loop = _loop_or_none()
    if loop is None:
        return _unavailable()
    try:
        status = loop.stop()
    except Exception as exc:
        reason = f"auto loop stop failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe({"ok": True, "status": status,
                       "checked_at": _now_iso()})


def auto_status(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /auto/status — running flag, executor, counters, decisions."""
    loop = _loop_or_none()
    if loop is None:
        return _unavailable()
    try:
        status = loop.status()
    except Exception as exc:
        reason = f"auto loop status failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe({"ok": True, "status": status,
                       "checked_at": _now_iso()})


def auto_decisions(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /auto/decisions?limit= — the bounded decision流水."""
    loop = _loop_or_none()
    if loop is None:
        return _unavailable()
    payload = dict(payload or {})
    try:
        limit = int(payload.get("limit", DEFAULT_LIMIT) or DEFAULT_LIMIT)
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    limit = max(1, min(limit, MAX_LIMIT))
    try:
        decisions = loop.decisions(limit)
    except Exception as exc:
        reason = f"auto decisions read failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe({"ok": True, "count": len(decisions),
                       "decisions": decisions, "checked_at": _now_iso()})


def _bars_df(payload: Dict[str, Any]) -> Any:
    routes = _routes_mod()
    if routes is None or not hasattr(routes, "bars_to_df"):
        raise ValueError("api routes module unavailable (后端路由模块不可用)")
    return routes.bars_to_df(payload)


def auto_bar(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /auto/bar — feed one closed bar (or a frames map) to the loop."""
    loop = _loop_or_none()
    if loop is None:
        return _unavailable()
    payload = dict(payload or {})

    frames = payload.get("frames")
    if isinstance(frames, dict) and frames:
        df_map: Dict[str, Any] = {}
        for symbol, frame in frames.items():
            if not isinstance(frame, dict):
                continue
            try:
                df_map[str(symbol).upper()] = {
                    "df": _bars_df(frame),
                    "tick": frame.get("tick"),
                }
            except Exception as exc:
                return {"ok": False, "error": str(exc), "reason": str(exc)}
        try:
            results = loop.run_once(df_map)
        except Exception as exc:
            reason = f"auto loop run_once failed: {exc}"
            return {"ok": False, "error": reason, "reason": reason}
        return _json_safe({"ok": True, "results": results,
                           "checked_at": _now_iso()})

    symbol = str(payload.get("symbol") or "XAUUSD").upper()
    has_bars = any(payload.get(k) for k in ("bars", "data", "ohlc", "csv"))
    if not has_bars:
        reason = ("no bars supplied: POST /auto/bar with {'bars': [...]} "
                  "(or 'csv') so the loop has a closed bar to process "
                  "(未提供K线数据)")
        return {"ok": False, "error": reason, "reason": reason}
    try:
        df = _bars_df(payload)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "reason": str(exc)}
    try:
        result = loop.on_closed_bar(symbol, df, payload.get("tick"))
    except Exception as exc:
        reason = f"auto loop bar failed: {exc}"
        return {"ok": False, "error": reason, "reason": reason}
    return _json_safe({"ok": bool(result.get("ok", True)), "result": result,
                       "checked_at": _now_iso()})


# ---------------------------------------------------------------------------
# Aliases (discoverability for other packages / tests)
# ---------------------------------------------------------------------------

start_route = auto_start
stop_route = auto_stop
status_route = auto_status
bar_route = auto_bar
decisions_route = auto_decisions


# ---------------------------------------------------------------------------
# Framework-free dispatch (so handlers are reachable without fastapi)
# ---------------------------------------------------------------------------

HANDLERS = {
    ("POST", "/auto/start"): auto_start,
    ("POST", "/auto/stop"): auto_stop,
    ("GET", "/auto/status"): auto_status,
    ("POST", "/auto/bar"): auto_bar,
    ("GET", "/auto/decisions"): auto_decisions,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    """Route a (method, path, payload) triple to the plain handlers."""
    method = method.upper()
    raw_path, _, query = path.partition("?")
    path = "/" + raw_path.strip("/")
    merged: Dict[str, Any] = {}
    if query:
        for key, values in parse_qs(query).items():
            if values:
                merged[key] = values[0]
    if payload:
        merged.update(payload)
    fn = HANDLERS.get((method, path))
    if fn is not None:
        return fn(merged or None)
    return {"ok": False, "error": "no route for %s %s" % (method, path)}


# ---------------------------------------------------------------------------
# FastAPI router (only when fastapi is installed)
# ---------------------------------------------------------------------------

router = None

try:  # pragma: no cover - exercised only in environments with fastapi
    from fastapi import APIRouter, Body

    router = APIRouter()

    @router.post("/auto/start")
    def _api_auto_start(payload: dict = Body(default={})):
        return auto_start(payload)

    @router.post("/auto/stop")
    def _api_auto_stop():
        return auto_stop()

    @router.get("/auto/status")
    def _api_auto_status():
        return auto_status()

    @router.post("/auto/bar")
    def _api_auto_bar(payload: dict = Body(default={})):
        return auto_bar(payload)

    @router.get("/auto/decisions")
    def _api_auto_decisions(limit: int = DEFAULT_LIMIT):
        return auto_decisions({"limit": limit})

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
