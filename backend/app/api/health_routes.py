"""Health routes with plain handlers and optional FastAPI integration.

Readiness requires backend imports, a readable paper account and writable
data storage. Gateway wiring is additionally critical when the live gate
is open. AI configuration is advisory: no provider requests or gateway
connections are made. Probes never create missing application directories.
"""

from __future__ import annotations

import importlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

__all__ = [
    "router", "register_routes", "dispatch", "HANDLERS",
    "health", "health_ready", "health_version",
    "health_route", "ready_route", "version_route",
]

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_APP_PACKAGE = __package__.rsplit(".", 1)[0]
_CRITICAL_CHECKS = ("backend_imports", "paper_account", "data_dir_writable")


def _load(module: str):
    """Use the current package namespace so injected sibling state is shared."""
    return importlib.import_module("%s.%s" % (_APP_PACKAGE, module))


def health_version(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /health/version — expose known metadata, never guessed dates."""
    result: Dict[str, Any] = {"ok": True, "app": "gold-quant-app"}
    try:
        version = getattr(importlib.import_module(_APP_PACKAGE), "__version__", None)
        if isinstance(version, str) and version.strip():
            result["version"] = version.strip()
    except Exception:
        pass
    try:
        spec = (_PROJECT_ROOT / "CODEX_TASK.md").read_text(encoding="utf-8")
        match = re.search(
            r"^\s*(?:#{1,6}\s*)?(?:spec(?:ification)?[ _-]*)?"
            r"(?:version|版本)\s*[:：=]\s*[vV]?(\d+(?:\.\d+)*"
            r"(?:[-+][\w.-]+)?)\s*$",
            spec, re.IGNORECASE | re.MULTILINE,
        )
        if match:
            result["spec_version"] = match.group(1)
    except (OSError, UnicodeError):
        pass
    return result


def _live_gate() -> Dict[str, Any]:
    try:
        settings = _load("core.config").get_settings()
        env_enabled = os.environ.get("GOLDQUANT_LIVE") == "1"
        return {
            "ok": True,
            "env_enabled": env_enabled,
            "master_live_enabled": bool(settings.master_live_enabled),
            "dry_run": bool(settings.dry_run),
            "allowed": bool(env_enabled and settings.is_live),
        }
    except Exception as exc:
        return {"ok": False, "allowed": False,
                "detail": "live gate unavailable (%s)" % type(exc).__name__}


def health(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /health — process liveness; dependency failures belong to ready."""
    gate = _live_gate()
    return {**health_version(), "status": "ok",
            "mode": "live" if gate["allowed"] else "paper",
            "live_gate": gate}


def _backend_imports():
    modules = ("core.config", "core.risk_manager", "core.paper_account",
               "core.scheduler", "api.routes")
    failures = []
    for module in modules:
        try:
            _load(module)
        except Exception as exc:
            failures.append("%s (%s)" % (module, type(exc).__name__))
    if failures:
        return False, "failed imports: " + ", ".join(failures)
    return True, "backend config, risk, paper account, scheduler and routes imported"


def _paper_account():
    result = _load("api.paper_routes").paper_account_info()
    ok = result.get("ok") is True and isinstance(result.get("account"), dict)
    return ok, ("paper account snapshot reachable" if ok
                else "paper account snapshot unavailable or invalid")


def _gateway_client():
    login_client = _load("api.gateway_routes").get_gateway_client()
    execution_client = _load("api.routes").get_state().get("gateway")
    wired = login_client is not None or execution_client is not None
    return wired, ("gateway client wired; connectivity not probed" if wired
                   else "gateway client not wired")


def _ai_providers():
    statuses = _load("ai.providers").provider_statuses()
    count = sum(1 for provider in statuses if provider.get("available") is True)
    return count > 0, ("%d of %d AI providers configured/available locally; "
                       "remote connectivity not probed" % (count, len(statuses)))


def _data_dir_writable():
    directory = Path(_load("core.config").get_settings().data_dir)
    if not directory.is_dir():
        return False, "configured data directory missing or not a directory"
    # A real write detects read-only mounts/ACLs that os.access can miss.
    # TemporaryFile is unnamed where supported, otherwise removed on close.
    with tempfile.TemporaryFile(dir=directory) as probe:
        probe.write(b"health readiness probe\n")
        probe.flush()
        os.fsync(probe.fileno())
    return True, "configured data directory write succeeded"


def health_ready(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /health/ready — independent, honest checks of local dependencies."""
    checks = []
    for name, probe in (
        ("backend_imports", _backend_imports),
        ("paper_account", _paper_account),
        ("gateway_client", _gateway_client),
        ("ai_providers", _ai_providers),
        ("data_dir_writable", _data_dir_writable),
    ):
        try:
            ok, detail = probe()
        except Exception as exc:
            # Exception messages may contain credentials or connection URLs.
            ok, detail = False, "%s check failed (%s)" % (name, type(exc).__name__)
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
    gate = _live_gate()
    critical = list(_CRITICAL_CHECKS)
    if gate["allowed"]:
        critical.append("gateway_client")
    ok = gate["ok"] and all(c["ok"] for c in checks if c["name"] in critical)
    return {"ok": bool(ok), "checks": checks, "critical_checks": critical,
            "mode": "live" if gate["allowed"] else "paper", "live_gate": gate}


health_route = health
ready_route = health_ready
version_route = health_version

HANDLERS = {
    ("GET", "/health"): health,
    ("GET", "/health/ready"): health_ready,
    ("GET", "/health/version"): health_version,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    """Route a (method, path, payload) triple without requiring FastAPI."""
    method = method.upper()
    path = "/" + path.strip("/")
    fn = HANDLERS.get((method, path))
    if fn is not None:
        return fn(payload)
    return {"ok": False, "error": "no route for %s %s" % (method, path)}


router = None

try:  # pragma: no cover - optional dependency
    from fastapi import APIRouter, Response

    router = APIRouter()

    @router.get("/health")
    def _api_health():
        return health()

    @router.get("/health/ready")
    def _api_health_ready(response: Response):
        result = health_ready()
        if not result["ok"]:
            response.status_code = 503
        return result

    @router.get("/health/version")
    def _api_health_version():
        return health_version()

except Exception:  # plain handlers remain usable without FastAPI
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
