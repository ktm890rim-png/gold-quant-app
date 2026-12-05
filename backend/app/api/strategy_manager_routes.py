"""Strategy-manager API layer for the gold-quant backend (package #75).

Fronts the strategy-manager agent
(:mod:`app.ai.strategy_manager`), which keeps a scorecard for every
registered strategy, manages its lifecycle
(active | observe | paused | retired), emits recommendations, and — in
paper context only — auto-pauses strategies that breach hard lines:

- ``GET  /strategy-manager/status``          scorecards + lifecycle + paused list
- ``POST /strategy-manager/review``          run one review cycle; returns
  recommendations plus any auto-pauses it performed
- ``GET  /strategy-manager/recommendations`` latest recommendation list
- ``POST /strategy-manager/set-state``       the OWNER's manual override:
  ``{"key": ..., "state": ...}`` — the user's decision wins and the
  manager never overrides it afterwards

Like ``paper_routes.py``, the route logic lives in plain module-level
functions so it is unit-testable without fastapi installed; when fastapi
*is* available an ``APIRouter`` is built at the bottom and re-exported
as ``router``.

The agent import is guarded: if ``strategy_manager`` cannot be imported,
this module still loads and every handler honestly returns ``ok: False``
with the reason — no fake scorecards anywhere.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    # plain handlers
    "manager_status",
    "manager_review",
    "manager_recommendations",
    "manager_set_state",
    # state / injection (used by app.main / tests)
    "set_manager",
    "get_manager_instance",
    "reset_state",
    "UNAVAILABLE_REASON",
    # aliases
    "status_route",
    "review_route",
    "recommendations_route",
    "set_state_route",
]

# ---------------------------------------------------------------------------
# Guarded agent import — the module must load even if the agent is
# missing or broken.
# ---------------------------------------------------------------------------

try:  # package import (backend on sys.path as `app`)
    from ..ai.strategy_manager import StrategyManagerAgent, get_manager
except Exception:  # pragma: no cover - fallback import shapes
    try:
        from app.ai.strategy_manager import StrategyManagerAgent, get_manager  # type: ignore
    except Exception:
        StrategyManagerAgent = None  # type: ignore[assignment]
        get_manager = None  # type: ignore[assignment]

UNAVAILABLE_REASON = (
    "strategy manager unavailable "
    "(策略总管不可用：app.ai.strategy_manager 未能加载)"
)


# ---------------------------------------------------------------------------
# Module state: an injectable agent instance (tests / app wiring).
# When nothing is injected, the agent module's shared singleton is used.
# ---------------------------------------------------------------------------

_STATE: Dict[str, Any] = {"manager": None}


def set_manager(manager: Any) -> None:
    """Inject the StrategyManagerAgent instance used by the handlers."""
    _STATE["manager"] = manager


def get_manager_instance() -> Any:
    if _STATE.get("manager") is not None:
        return _STATE["manager"]
    if get_manager is not None:
        return get_manager()
    return None


def reset_state() -> None:
    _STATE["manager"] = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unavailable() -> Dict[str, Any]:
    return {"ok": False, "error": UNAVAILABLE_REASON, "reason": UNAVAILABLE_REASON}


def _manager_or_none() -> Any:
    try:
        return get_manager_instance()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Plain handlers
# ---------------------------------------------------------------------------

def manager_status(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /strategy-manager/status — scorecards + lifecycle + paused list."""
    manager = _manager_or_none()
    if manager is None:
        return _unavailable()
    try:
        result = manager.status()
    except Exception as exc:
        reason = f"strategy manager status failed ({type(exc).__name__})"
        return {"ok": False, "error": reason, "reason": reason}
    result = dict(result)
    result.setdefault("ok", True)
    result["checked_at"] = _now_iso()
    return result


def manager_review(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /strategy-manager/review — run one review cycle.

    Body may carry ``{"with_ai": bool}`` to force the optional AI
    commentary on/off for this cycle.
    """
    payload = payload or {}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "payload must be an object"}
    manager = _manager_or_none()
    if manager is None:
        return _unavailable()
    with_ai = payload.get("with_ai")
    if with_ai is not None and not isinstance(with_ai, bool):
        reason = "with_ai must be a boolean (with_ai 必须是布尔值)"
        return {"ok": False, "error": reason, "reason": reason}
    try:
        result = manager.review(with_ai=with_ai)
    except Exception as exc:
        reason = f"strategy manager review failed ({type(exc).__name__})"
        return {"ok": False, "error": reason, "reason": reason}
    result = dict(result)
    result.setdefault("ok", True)
    result["checked_at"] = _now_iso()
    return result


def manager_recommendations(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /strategy-manager/recommendations — latest recommendation list."""
    manager = _manager_or_none()
    if manager is None:
        return _unavailable()
    try:
        result = manager.recommendations()
    except Exception as exc:
        reason = f"strategy manager recommendations failed ({type(exc).__name__})"
        return {"ok": False, "error": reason, "reason": reason}
    result = dict(result)
    result.setdefault("ok", True)
    result["checked_at"] = _now_iso()
    return result


def manager_set_state(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /strategy-manager/set-state — the OWNER's manual override.

    Body: ``{"key": <strategy key>, "state": <lifecycle state>,
    "note": <optional>}``. A state set here is recorded with
    source='owner' and the manager will never auto-change it.
    """
    payload = payload or {}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "payload must be an object"}
    key = payload.get("key") or payload.get("strategy") or payload.get("strategy_key")
    state = payload.get("state")
    if not key or not isinstance(key, str):
        reason = "key is required (缺少策略 key)"
        return {"ok": False, "error": reason, "reason": reason}
    if not state or not isinstance(state, str):
        reason = "state is required (缺少目标状态)"
        return {"ok": False, "error": reason, "reason": reason}
    manager = _manager_or_none()
    if manager is None:
        return _unavailable()
    try:
        result = manager.set_state(
            key.strip(), state.strip(),
            source="owner",
            note=str(payload.get("note") or "用户在 App 里手动设定"),
        )
    except Exception as exc:
        reason = f"strategy manager set-state failed ({type(exc).__name__})"
        return {"ok": False, "error": reason, "reason": reason}
    result = dict(result)
    result["checked_at"] = _now_iso()
    return result


# ---------------------------------------------------------------------------
# Aliases (discoverability for other packages / tests)
# ---------------------------------------------------------------------------

status_route = manager_status
review_route = manager_review
recommendations_route = manager_recommendations
set_state_route = manager_set_state


# ---------------------------------------------------------------------------
# Framework-free dispatch (so handlers are reachable without fastapi)
# ---------------------------------------------------------------------------

HANDLERS = {
    ("GET", "/strategy-manager/status"): manager_status,
    ("POST", "/strategy-manager/review"): manager_review,
    ("GET", "/strategy-manager/recommendations"): manager_recommendations,
    ("POST", "/strategy-manager/set-state"): manager_set_state,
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

    @router.get("/strategy-manager/status")
    def _api_manager_status():
        return manager_status()

    @router.post("/strategy-manager/review")
    def _api_manager_review(payload: dict = Body(default=None)):
        return manager_review(payload)

    @router.get("/strategy-manager/recommendations")
    def _api_manager_recommendations():
        return manager_recommendations()

    @router.post("/strategy-manager/set-state")
    def _api_manager_set_state(payload: dict = Body(default=None)):
        return manager_set_state(payload)

except Exception:  # fastapi not installed — plain handlers still work
    router = None


def register_routes(app: Any) -> Any:
    """Attach the FastAPI router to an app when available; else no-op."""
    if router is not None and app is not None:
        app.include_router(router)
    return app
