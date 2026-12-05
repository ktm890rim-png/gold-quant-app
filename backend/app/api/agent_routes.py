"""Multi-agent council API layer for the gold-quant backend (package #70).

This module fronts the agent council (``app.ai.agents.AgentCouncil``)
for the frontend council console (package #71):

- ``GET  /agents``         the six council roles, each with its bound
  provider, model, availability, weight and veto power
- ``POST /agents/discuss`` run ONE council session now on bars supplied
  in the payload (``{"symbol", "timeframe", "bars": [...], "signal"?,
  "positions"?, "account"?, "indicators"?, "news_blocked"?}``);
  too few bars is a clear not-enough-data error, never a crash
- ``GET  /agents/last``    the last council transcript (full opinions,
  consensus, veto flag and final decision), or an honest "no session
  yet" when the council has never convened

Like ``routes.py`` / ``ai_routes.py``, the route logic lives in plain
module-level functions so it is unit-testable without fastapi installed;
when fastapi *is* available an ``APIRouter`` is built at the bottom and
re-exported as ``router``.

The ``ai.agents`` module itself is import-guarded: this module always
loads, and when the council layer is missing the handlers return
``{"ok": False, "reason": ...}`` instead of raising.

Safety posture (project-wide, unchanged by this layer):

- The council NEVER places, modifies or cancels an order and never
  bypasses the RiskManager. Its decision is an AI-stage verdict for the
  auto loop; the risk officer's veto can only force a skip.
- No credentials anywhere: provider keys are read from the environment
  by the ``ai`` package itself; this module never touches them.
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
    "list_agents",
    "discuss_handler",
    "last_transcript",
    "support_handler",
    "data_quality_precheck",
    # state / helpers (used by app.main / tests)
    "set_council",
    "reset_state",
    "MIN_BARS_FOR_COUNCIL",
    # aliases
    "list_agents_route",
    "discuss_route",
    "last_route",
]

DEFAULT_SYMBOL = "XAUUSD"
DEFAULT_TIMEFRAME = "M5"

# Bars below this cannot support a meaningful council context, so
# /agents/discuss refuses early with a clear not-enough-data error
# (same threshold as /ai/analyze).
MIN_BARS_FOR_COUNCIL = 20


# ---------------------------------------------------------------------------
# Optional ai.agents package (import-guarded: this module must import and
# its plain handlers must stay usable even without the council layer).
# ---------------------------------------------------------------------------

def _try_import(path: str):
    try:
        import importlib

        return importlib.import_module(path)
    except Exception:
        return None


def _load_agents_module():
    parent = __package__.rsplit(".", 1)[0] if __package__ else "app"
    mod = _try_import(parent + ".ai.agents")
    if mod is None:
        mod = _try_import("app.ai.agents")
    if mod is None:
        mod = _try_import("backend.app.ai.agents")
    return mod


def _load_extra_module():
    parent = __package__.rsplit(".", 1)[0] if __package__ else "app"
    return (_try_import(parent + ".ai.agents_extra")
            or _try_import("app.ai.agents_extra")
            or _try_import("backend.app.ai.agents_extra"))


def _support_bindings(council):
    """Use the council's provider registry and explicit environment bindings."""
    import os

    mod, extra = _load_agents_module(), _load_extra_module()
    if mod is None or extra is None:
        return []
    env = getattr(council, "_env", None)
    env = os.environ if env is None else env
    providers_fn = getattr(council, "_providers", None)
    providers = list(providers_fn()) if callable(providers_fn) else []
    available = [p for p in providers if mod._provider_available(p)]
    available.sort(key=lambda p: mod._provider_key(p) != "codex")
    by_name = {mod._provider_key(p): p for p in providers}
    rows = []
    rotation = 0
    for role in extra.SUPPORT_AGENTS:
        wanted = str(env.get("AGENT_PROVIDER_" + role["env_suffix"], "")).strip().lower()
        if wanted:
            provider = by_name.get(wanted)
        else:
            provider = available[rotation % len(available)] if available else None
            rotation += 1
        rows.append((role, provider))
    return rows


def _run_support(role, provider, context, council):
    mod, extra = _load_agents_module(), _load_extra_module()
    result = {"agent_key": role["key"], "agent": role["name"],
              "group": "support", "veto": False, "veto_power": False,
              "provider": mod._provider_name(provider) if provider is not None else None,
              "verdict": "abstain", "confidence": 0.0, "comment": "",
              "key_points": [], "flags": [], "abstained": True}
    try:
        if provider is None or not mod._provider_available(provider):
            raise ValueError("support provider unavailable or unbound")
        raw = mod._call_agent(
            provider, role["prompt"] + extra.SUPPORT_OUTPUT_SPEC + "\n\n" + context,
            role["prompt"], getattr(council, "per_agent_timeout", 20.0))
        parsed = extra.parse_support_result(raw)
        if parsed is None or parsed["verdict"] not in role["verdicts"]:
            raise ValueError("invalid support verdict contract")
        return {**result, **parsed, "abstained": False, "reason": ""}
    except Exception as exc:
        reason = "support agent abstained: %s" % exc
        return {**result, "comment": reason, "reason": reason}


def data_quality_precheck(context, health=None, council=None):
    """Run only the data-quality adviser; absence is an honest abstention."""
    import json

    try:
        council = council if council is not None else _get_council()
        for role, provider in _support_bindings(council):
            if role["key"] == "data_quality":
                rendered = context if isinstance(context, str) else json.dumps(_json_safe(context), ensure_ascii=False)
                if health is not None:
                    rendered += "\nhealth=" + json.dumps(_json_safe(health), ensure_ascii=False)
                return _run_support(role, provider, rendered, council)
    except Exception as exc:
        reason = "data quality unavailable: %s" % exc
    else:
        reason = "data quality agent unavailable"
    return {"verdict": "abstain", "confidence": 0.0, "comment": reason,
            "key_points": [], "flags": [], "abstained": True, "reason": reason}


def support_handler(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /agents/support — independent advisory verdicts, never votes."""
    import json

    council = _get_council()
    try:
        bindings = _support_bindings(council)
        context = json.dumps(_json_safe(payload or {"note": "No market, position or report context supplied"}), ensure_ascii=False)
        results = [_run_support(role, provider, context, council)
                   for role, provider in bindings]
    except Exception as exc:
        return {"ok": False, "reason": str(exc), "count": 0, "agents": []}
    return _json_safe({"ok": bool(bindings), "count": len(results), "agents": results})


def _agents_unavailable_reason() -> Optional[str]:
    """None when the council layer is usable, else a readable reason."""
    mod = _load_agents_module()
    if mod is None or not callable(getattr(mod, "AgentCouncil", None)):
        return "agent council unavailable (app.ai.agents not installed yet)"
    return None


# ---------------------------------------------------------------------------
# Module state: injected council + last transcript served by this layer
# ---------------------------------------------------------------------------

_INJECTED: Dict[str, Any] = {"council": None}
_LAST: Dict[str, Any] = {}


def set_council(council: Any) -> None:
    """Inject a ready AgentCouncil instance (used by app wiring / tests)."""
    _INJECTED["council"] = council


def reset_state() -> None:
    _INJECTED["council"] = None
    _LAST.clear()


def _get_council():
    """The council to serve with: injected instance first, then the
    agents module's shared default, then a fresh AgentCouncil."""
    if _INJECTED.get("council") is not None:
        return _INJECTED["council"]
    mod = _load_agents_module()
    if mod is None:
        return None
    getter = getattr(mod, "get_default_council", None)
    if callable(getter):
        try:
            return getter()
        except Exception:
            pass
    cls = getattr(mod, "AgentCouncil", None)
    if callable(cls):
        try:
            return cls()
        except Exception:
            return None
    return None


# ---------------------------------------------------------------------------
# Small helpers (mirroring routes.py / ai_routes.py)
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


def _bars_to_df(payload: Dict[str, Any]):
    """Contract OHLC DataFrame from a payload (reuses routes.bars_to_df
    when available, else a local equivalent of the same contract)."""
    routes = _try_import("app.api.routes") or _try_import("backend.app.api.routes")
    fn = getattr(routes, "bars_to_df", None) if routes is not None else None
    if callable(fn):
        return fn(payload)

    import io

    import pandas as pd

    df = None
    if payload.get("csv"):
        df = pd.read_csv(io.StringIO(str(payload["csv"])))
    else:
        rows = payload.get("bars")
        if rows is None:
            rows = payload.get("data")
        if rows is None:
            rows = payload.get("ohlc")
        if rows is not None:
            df = pd.DataFrame(rows)
    if df is None:
        raise ValueError("payload must include 'bars' (list of OHLC rows) or 'csv' text")
    df.columns = [str(c).strip().lower() for c in df.columns]
    required = ["open", "high", "low", "close"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError("bars missing required columns: %s" % ", ".join(missing))
    if "time" not in df.columns:
        df.insert(0, "time", range(len(df)))
    if "volume" not in df.columns:
        df["volume"] = 0
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    if len(df) < 2:
        raise ValueError("need at least 2 valid bars to run")
    return df[["time", "open", "high", "low", "close", "volume"]]


def _not_enough_data(got: int, detail: Optional[str] = None) -> Dict[str, Any]:
    msg = ("not enough data: /agents/discuss needs at least %d bars, got %d"
           % (MIN_BARS_FOR_COUNCIL, got))
    if detail:
        msg = "%s (%s)" % (msg, detail)
    return {"ok": False, "error": msg, "reason": msg,
            "bars": got, "min_bars": MIN_BARS_FOR_COUNCIL}


# ---------------------------------------------------------------------------
# Roles: GET /agents
# ---------------------------------------------------------------------------

def list_agents(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /agents — the six council roles and their provider bindings."""
    reason = _agents_unavailable_reason()
    if reason is not None:
        return {"ok": False, "error": reason, "reason": reason,
                "source": "unavailable", "count": 0, "agents": []}
    council = _get_council()
    if council is None:
        reason = "agent council unavailable (cannot instantiate AgentCouncil)"
        return {"ok": False, "error": reason, "reason": reason,
                "source": "unavailable", "count": 0, "agents": []}
    status_fn = getattr(council, "roles_status", None)
    if not callable(status_fn):
        reason = "agent council exposes no roles_status()"
        return {"ok": False, "error": reason, "reason": reason,
                "source": "unavailable", "count": 0, "agents": []}
    try:
        agents = [dict(a, group="council",
                       veto=a.get("role") == "risk_officer",
                       veto_power=a.get("role") == "risk_officer")
                  for a in status_fn()]
        mod = _load_agents_module()
        for role, provider in _support_bindings(council):
            agents.append({
                "role": role["key"], "agent": role["name"],
                "group": "support", "veto": False, "veto_power": False,
                "weight": 0.0,
                "provider": mod._provider_name(provider) if provider is not None else None,
                "model": getattr(provider, "model", None),
                "available": bool(provider is not None and mod._provider_available(provider)),
            })
    except Exception as exc:
        reason = "roles_status failed: %s" % exc
        return {"ok": False, "error": reason, "reason": reason,
                "source": "ai.agents", "count": 0, "agents": []}
    return _json_safe({
        "ok": True,
        "source": "ai.agents",
        "count": len(agents),
        "available_count": sum(1 for a in agents if a.get("available")),
        "agents": agents,
    })


# ---------------------------------------------------------------------------
# Discuss: POST /agents/discuss  +  last transcript: GET /agents/last
# ---------------------------------------------------------------------------

def discuss_handler(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /agents/discuss — convene ONE council session on the payload."""
    payload = dict(payload or {})
    symbol = str(payload.get("symbol") or DEFAULT_SYMBOL).upper()
    timeframe = str(payload.get("timeframe") or payload.get("tf")
                    or payload.get("period") or DEFAULT_TIMEFRAME)

    raw_bars = payload.get("bars")
    if raw_bars is None:
        raw_bars = payload.get("data") or payload.get("ohlc")
    if not raw_bars and not payload.get("csv"):
        return _not_enough_data(0, "payload must include 'bars' (list of OHLC rows)")
    try:
        df = _bars_to_df(payload)
    except (ValueError, TypeError) as exc:
        return _not_enough_data(0, str(exc))
    if len(df) < MIN_BARS_FOR_COUNCIL:
        return _not_enough_data(len(df))

    reason = _agents_unavailable_reason()
    if reason is not None:
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}
    council = _get_council()
    if council is None:
        reason = "agent council unavailable (cannot instantiate AgentCouncil)"
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}

    discuss = getattr(council, "discuss", None)
    if not callable(discuss):
        reason = "agent council exposes no discuss()"
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}

    signal = payload.get("signal")
    if not isinstance(signal, dict):
        signal = None
    indicators = payload.get("indicators")
    if indicators is None:
        indicators = payload.get("indicators_snapshot")
    if not isinstance(indicators, dict):
        indicators = None
    positions = payload.get("positions")
    if not isinstance(positions, list):
        positions = None
    account = payload.get("account")
    if not isinstance(account, dict):
        account = None
    news_events = payload.get("news_events")
    if not isinstance(news_events, list):
        news_events = None

    try:
        result = discuss(
            symbol,
            df,
            indicators_snapshot=indicators,
            positions=positions,
            account=account,
            signal=signal,
            news_blocked=bool(payload.get("news_blocked", False)),
            timeframe=timeframe,
            news_events=news_events,
            force=bool(payload.get("force", False)),
        )
    except Exception as exc:  # council failure is data, not a crash
        reason = "council session failed: %s" % exc
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}

    transcript = _json_safe(result)
    if not isinstance(transcript, dict):
        reason = "council returned a non-dict transcript"
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}

    record = {
        "symbol": symbol,
        "timeframe": timeframe,
        "bars": len(df),
        "discussed_at": _now_iso(),
        "transcript": transcript,
    }
    _LAST.clear()
    _LAST.update(record)
    return _json_safe({"ok": True, **record})


def last_transcript(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /agents/last — the most recent council transcript, if any."""
    # Prefer the council's own memory (covers sessions run by the auto
    # loop too), fall back to this layer's record of routed sessions.
    council = _get_council()
    if council is not None:
        getter = getattr(council, "last_transcript", None)
        if callable(getter):
            try:
                transcript = getter()
            except Exception:
                transcript = None
            if isinstance(transcript, dict) and transcript:
                return _json_safe({
                    "ok": True,
                    "source": "ai.agents",
                    "transcript": transcript,
                })
    if _LAST:
        return _json_safe({"ok": True, "source": "api.agent_routes", **_LAST})
    reason = "no council session yet (POST /agents/discuss first)"
    return {"ok": False, "error": reason, "reason": reason, "transcript": None}


# ---------------------------------------------------------------------------
# Aliases (discoverability for other packages / tests)
# ---------------------------------------------------------------------------

list_agents_route = list_agents
discuss_route = discuss_handler
last_route = last_transcript


# ---------------------------------------------------------------------------
# Framework-free dispatch (so handlers are reachable without fastapi)
# ---------------------------------------------------------------------------

HANDLERS = {
    ("GET", "/agents"): list_agents,
    ("GET", "/agents/support"): support_handler,
    ("POST", "/agents/discuss"): discuss_handler,
    ("GET", "/agents/last"): last_transcript,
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

    @router.get("/agents")
    def _api_list_agents():
        return list_agents()

    @router.post("/agents/discuss")
    def _api_discuss(payload: dict = Body(default={})):
        return discuss_handler(payload)

    @router.get("/agents/last")
    def _api_last():
        return last_transcript()

    @router.get("/agents/support")
    def _api_support(payload: Optional[dict] = Body(default=None)):
        return support_handler(payload)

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
