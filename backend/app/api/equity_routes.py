"""Paper equity history/stats/snapshot API, usable without FastAPI.

Mount ``router`` or call ``register_routes(app)`` during application wiring.
GET requests only read the journal; POST records the current paper account.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import parse_qs

try:
    from ..core.equity_history import get_equity_recorder, record_from_paper
except Exception:  # A missing optional engine must not break API imports.
    get_equity_recorder = None
    record_from_paper = None

try:
    from .paper_routes import get_paper_account_instance
except Exception:
    get_paper_account_instance = None

__all__ = ["router", "register_routes", "dispatch", "HANDLERS",
           "paper_equity_history", "paper_equity_stats", "paper_equity_snapshot",
           "set_recorder", "set_paper_account", "reset_state"]

DEFAULT_LIMIT = 500
MAX_LIMIT = 10000
_STATE: dict = {"recorder": None, "account": None}


def set_recorder(recorder: Any) -> None:
    """Inject a recorder for application wiring or isolated accounts."""
    _STATE["recorder"] = recorder


def set_paper_account(account: Any) -> None:
    """Override the account; otherwise share paper_routes' configured account."""
    _STATE["account"] = account


def reset_state() -> None:
    _STATE.update(recorder=None, account=None)


def _recorder() -> Any:
    if _STATE["recorder"] is not None:
        return _STATE["recorder"]
    if get_equity_recorder is None:
        raise RuntimeError("equity history engine unavailable")
    return get_equity_recorder()


def _error(exc: Any) -> dict:
    reason = str(exc)
    return {"ok": False, "error": reason, "reason": reason}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def paper_equity_history(payload: Optional[dict] = None) -> dict:
    """GET /paper/equity-history?limit=500 (0..10000, oldest first)."""
    try:
        value = (payload or {}).get("limit", DEFAULT_LIMIT)
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError("limit must be a nonnegative integer")
        limit = int(value)
        if not 0 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be between 0 and {MAX_LIMIT}")
        rows = _recorder().history(limit)
        return {"ok": True, "history": rows, "count": len(rows), "checked_at": _now()}
    except Exception as exc:
        return _error(exc)


def paper_equity_stats(payload: Optional[dict] = None) -> dict:
    """GET /paper/equity-stats; baseline is the first recorded equity."""
    try:
        return {"ok": True, "stats": _recorder().session_stats(), "checked_at": _now()}
    except Exception as exc:
        return _error(exc)


def paper_equity_snapshot(payload: Optional[dict] = None) -> dict:
    """POST /paper/equity-snapshot; all numbers come from the paper account."""
    try:
        if record_from_paper is None:
            raise RuntimeError("equity history engine unavailable")
        account = _STATE["account"]
        if account is None and get_paper_account_instance is not None:
            account = get_paper_account_instance()
        snapshot = record_from_paper(account=account, recorder=_recorder())
        if snapshot is None:
            raise RuntimeError("paper equity snapshot unavailable or persistence failed")
        return {"ok": True, "snapshot": snapshot, "checked_at": _now()}
    except Exception as exc:
        return _error(exc)


HANDLERS = {
    ("GET", "/paper/equity-history"): paper_equity_history,
    ("GET", "/paper/equity-stats"): paper_equity_stats,
    ("POST", "/paper/equity-snapshot"): paper_equity_snapshot,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> dict:
    """Framework-free dispatch, including query-string limits."""
    raw_path, _, query = path.partition("?")
    path = "/" + raw_path.strip("/")
    merged = {key: values[0] for key, values in parse_qs(query).items() if values}
    merged.update(payload or {})
    handler = HANDLERS.get((method.upper(), path))
    if handler is None:
        return _error(f"no route for {method.upper()} {path}")
    return handler(merged or None)


router = None
try:  # FastAPI is optional; plain handlers remain available without it.
    from fastapi import APIRouter

    router = APIRouter()

    @router.get("/paper/equity-history")
    def _api_equity_history(limit: int = DEFAULT_LIMIT):
        return paper_equity_history({"limit": limit})

    @router.get("/paper/equity-stats")
    def _api_equity_stats():
        return paper_equity_stats()

    @router.post("/paper/equity-snapshot")
    def _api_equity_snapshot():
        return paper_equity_snapshot()

except Exception:
    router = None


def register_routes(app: Any) -> bool:
    """Register on an existing app, matching sibling route modules."""
    if app is None or router is None:
        return False
    try:
        app.include_router(router)
        return True
    except Exception:
        return False
