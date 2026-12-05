"""FastAPI entry point for the gold-quant-app backend.

Import-guarded: this module imports cleanly even when ``fastapi`` is not
installed (the backtest engine, strategies and tests only need
pandas/numpy/stdlib). When fastapi IS available it exposes:

  GET  /health          liveness probe (also reports live-trading gate state)
  ...  api routes       included from ``app.api.routes`` when that module
                        provides a FastAPI ``router``
  WS   /ws/xauusd       stub stream broadcasting XAUUSD bars/ticks as JSON

Safety: the backend defaults to PAPER / DRY_RUN. Live order flow requires
GOLDQUANT_LIVE=1 in the environment AND the in-app master switch; this
module never enables live trading by itself and contains no credentials.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import time
from typing import Any, Dict, List, Optional, Set

__all__ = ["app", "FASTAPI_AVAILABLE", "live_trading_enabled", "main"]


def live_trading_enabled() -> bool:
    """True only when the operator explicitly opted into live trading.

    This is just the environment half of the gate; the in-app master
    switch (see app.core.config / risk manager) must also be on before
    any real order can be sent by the gateway.
    """
    return os.environ.get("GOLDQUANT_LIVE", "0") == "1"


try:  # ------------------------------------------------------------------
    # fastapi is optional for the pure-python parts of this project.
    from fastapi import FastAPI, WebSocket, WebSocketDisconnect

    FASTAPI_AVAILABLE = True
except Exception:  # pragma: no cover - exercised only without fastapi
    FastAPI = None  # type: ignore[assignment]
    WebSocket = None  # type: ignore[assignment]
    WebSocketDisconnect = None  # type: ignore[assignment]
    FASTAPI_AVAILABLE = False


# ---------------------------------------------------------------------------
# MT5 gateway login wiring (package #62)
#
# mt5-gateway/login_manager.py is NOT part of the ``app`` package (the
# gateway runs as its own process on the Windows VPS next to the MT5
# terminal), so it is loaded by file path via importlib. Everything is
# guarded: if the file or the module is unavailable, gateway_routes is
# simply left unwired and its handlers keep answering honestly with
# "gateway not connected to this backend yet".
# ---------------------------------------------------------------------------

_gateway_wiring_done = False


class _LoginManagerAdapter:
    """Expose LoginManager's verbs in the shape gateway_routes expects.

    The password flows straight through to the manager (which keeps it
    in memory only, on the gateway side); this adapter stores nothing.
    """

    def __init__(self, manager):  # type: ignore[no-untyped-def]
        self._manager = manager

    def login(self, login=None, password=None, server=None, **_kw):  # type: ignore[no-untyped-def]
        return self._manager.login(int(login), str(password), str(server))

    def logout(self):  # type: ignore[no-untyped-def]
        return self._manager.logout()

    def status(self):  # type: ignore[no-untyped-def]
        return self._manager.status()

    def reconnect(self):  # type: ignore[no-untyped-def]
        return self._manager.reconnect()

    def get_tick(self, symbol="XAUUSD"):  # type: ignore[no-untyped-def]
        return self._manager.get_tick(symbol)


def _load_login_manager_cls():  # type: ignore[no-untyped-def]
    """Load LoginManager from ../.. /mt5-gateway/login_manager.py."""
    import importlib.util
    from pathlib import Path

    gateway_file = (
        Path(__file__).resolve().parents[2] / "mt5-gateway" / "login_manager.py"
    )
    if not gateway_file.is_file():
        return None
    spec = importlib.util.spec_from_file_location(
        "goldquant_login_manager", str(gateway_file)
    )
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, "LoginManager", None)


def _wire_gateway_client() -> bool:
    """Inject a LoginManager-backed client into api.gateway_routes.

    Returns True when a client was wired. Never raises: any failure
    leaves gateway_routes in its honest not-connected state.
    """
    global _gateway_wiring_done
    if _gateway_wiring_done:
        return True
    try:
        try:
            from .api import gateway_routes
        except Exception:
            from app.api import gateway_routes  # type: ignore

        if gateway_routes.get_gateway_client() is not None:
            _gateway_wiring_done = True
            return True
        manager_cls = _load_login_manager_cls()
        if manager_cls is None:
            return False
        manager = manager_cls(
            terminal_path=os.environ.get("GOLDQUANT_MT5_PATH", "")
        )
        gateway_routes.set_gateway_client(_LoginManagerAdapter(manager))
        _gateway_wiring_done = True
        return True
    except Exception:
        return False


# Attempt wiring at import time too, so the framework-free dispatch in
# gateway_routes works even when the HTTP app is never created.
_wire_gateway_client()


def _optional_module(name: str):
    """Keep imports in this package family so singleton state is shared."""
    try:
        return importlib.import_module("." + name, package=__package__ or "app")
    except Exception:
        return None


def _inject(module_name: str, setter_name: str, value: Any) -> None:
    """A failed optional route must not prevent wiring its siblings."""
    try:
        setter = getattr(_optional_module(module_name), setter_name, None)
        if callable(setter):
            setter(value)
    except Exception:
        pass


class _PaperExecutorAdapter:
    """ManualTrader's position API over the shared paper account.

    Deliberately omit bulk close: PaperAccount.close_all expects a price
    map, whereas ManualTrader passes a position list. Its per-ticket path
    uses the account's latest marked prices instead.
    """

    def __init__(self, account: Any, risk: Any) -> None:
        self.account = account
        self.risk = risk

    @property
    def _last_prices(self):
        return self.account._last_prices

    def get_positions(self):
        self.risk.update_equity(self.account.get_account()["equity"])
        return self.account.get_positions()

    def open_position(self, *args, **kwargs):
        return self.account.open_position(*args, **kwargs)

    def close_position(self, ticket, price):
        return self.account.close_position(ticket, price)

    def modify_sltp(self, ticket, sl=None, tp=None):
        return self.account.modify_sltp(ticket, sl=sl, tp=tp)


def _wire_execution_stack() -> Dict[str, Any]:
    """Construct shared, idle paper services; never start trading here."""
    services: Dict[str, Any] = {}
    for key, module_name, getter, route_name, setter in (
        ("paper", "core.paper_account", "get_paper_account", "paper_routes", "set_paper_account"),
        ("council", "ai.agents", "get_default_council", "agent_routes", "set_council"),
        ("manager", "ai.strategy_manager", "get_manager", "strategy_manager_routes", "set_manager"),
        ("hunter", "ai.strategy_hunter", "get_hunter", "strategy_hunter_routes", "set_hunter"),
    ):
        try:
            services[key] = getattr(_optional_module(module_name), getter)()
        except Exception:
            continue
        _inject("api." + route_name, setter, services[key])

    paper = services.get("paper")
    if paper is not None:
        try:
            manager_module = _optional_module("ai.strategy_manager")
            manager_module.set_trades_provider(paper.get_trades)
        except Exception:
            pass
        try:
            risk = _optional_module("api.routes").get_risk_manager_obj()
            if risk.day_start_equity is None:
                risk.start_day(paper.get_account()["equity"])
            core = _optional_module("core.manual_trader")
            executor = _PaperExecutorAdapter(paper, risk)
            trader = core.ManualTrader(executor=executor, risk_manager=risk)
            queue = core.PendingQueue(trader=trader)
            services.update(executor=executor, trader=trader, queue=queue, risk=risk)
        except Exception:
            pass
        else:
            _inject("api.manual_routes", "set_manual_trader", trader)
            _inject("api.manual_routes", "set_pending_queue", queue)
            _inject("core.auto_trader", "set_pending_queue", queue)

    if "queue" in services:
        try:
            registry = _optional_module("strategies.registry").STRATEGIES
            manager = services.get("manager")
            paused = set(manager.paused_strategies()) if manager is not None else set()
            enabled = [key for key in registry if key not in paused]
            loop = _optional_module("core.ai_auto_loop").AiAutoLoop(
                config={"enabled_strategies": enabled},
                # An empty list otherwise falls back to the entire registry.
                strategies={} if not enabled else None,
                executor=paper, risk_manager=services["risk"],
                pending_queue=services["queue"], council=services.get("council"),
            )
            services["loop"] = loop
        except Exception:
            pass
        else:
            _inject("api.auto_routes", "set_loop", loop)
            _inject("api.feed_routes", "set_auto_loop", loop)

    for module_name, class_name, route_name in (
        ("agent_workers", "WorkerRuntime", "agent_worker_routes"),
        ("agent_colleagues", "ColleagueRuntime", "agent_colleague_routes"),
    ):
        try:
            runtime_cls = getattr(_optional_module("ai." + module_name), class_name)
            runtime = runtime_cls(paper_account=paper,
                                  manager=services.get("manager"),
                                  hunter=services.get("hunter"))
            services[module_name] = runtime
        except Exception:
            continue
        _inject("api." + route_name, "set_runtime", runtime)
    return services


# Wire plain handlers too when FastAPI is absent. All services remain idle.
_services = _wire_execution_stack()


def _include_extra_routers(application) -> None:  # type: ignore[no-untyped-def]
    """Include all optional API groups using their existing mount helpers.

    Each api module follows the same pattern (``register_routes(app)``
    helper and/or a module-level ``router``); absence of any of them
    must not stop the backend from booting.
    """
    for mod_name in ("indicator_routes", "ai_routes", "gateway_routes",
                     "signal_routes", "manual_routes", "paper_routes",
                     "auto_routes", "agent_routes", "strategy_manager_routes",
                     "strategy_hunter_routes", "equity_routes", "health_routes",
                     "feed_routes", "quotes_routes", "agent_worker_routes",
                     "agent_colleague_routes"):
        router = None
        module = None
        module = _optional_module("api." + mod_name)
        if module is None:
            continue
        try:
            register = getattr(module, "register_routes", None)
            if callable(register) and register(application):
                continue
            router = getattr(module, "router", None)
            if router is not None:
                application.include_router(router)
        except Exception:
            continue


# ---------------------------------------------------------------------------
# WebSocket connection registry (used by the /ws/xauusd stub broadcaster)
# ---------------------------------------------------------------------------

_ws_clients: Set[Any] = set()


async def broadcast_bar(bar: Dict[str, Any]) -> None:
    """Push one bar dict to every connected /ws/xauusd client."""
    dead: List[Any] = []
    payload = json.dumps({"type": "bar", "data": bar})
    for ws in list(_ws_clients):
        try:
            await ws.send_text(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _ws_clients.discard(ws)


def _demo_bar_stream(symbol: str = "XAUUSD"):
    """Yield simple synthetic bars so the WS stub works without MT5.

    Clearly a stub: prices are a deterministic random walk seeded from a
    fixed base, NOT real market data. The gateway's tick_streamer
    replaces this feed when a real MT5 terminal is connected.
    """
    import random

    price = 2350.0
    bar_index = 0
    while True:
        drift = random.uniform(-1.5, 1.5)
        open_ = price
        close = price + drift
        high = max(open_, close) + abs(random.uniform(0.0, 0.8))
        low = min(open_, close) - abs(random.uniform(0.0, 0.8))
        bar = {
            "symbol": symbol,
            "time": int(time.time()) - (bar_index * 300),
            "open": round(open_, 2),
            "high": round(high, 2),
            "low": round(low, 2),
            "close": round(close, 2),
            "volume": 0,
            "stub": True,
        }
        price = close
        bar_index += 1
        yield bar


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------

def create_app():  # type: ignore[no-untyped-def]
    """Build the FastAPI application, or return None without fastapi."""
    if not FASTAPI_AVAILABLE:
        return None

    application = FastAPI(
        title="Gold Quant App",
        version="0.1.0",
        description=(
            "XAUUSD multi-strategy quant backend. Default mode is "
            "PAPER / DRY_RUN; live trading requires GOLDQUANT_LIVE=1 "
            "plus the in-app master switch."
        ),
    )

    # Mount the richer health module first; retain the liveness fallback
    # only when that optional module could not register its endpoint.
    _include_extra_routers(application)

    async def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "service": "gold-quant-app",
            "mode": "LIVE" if live_trading_enabled() else "DRY_RUN",
            "live_env_gate": live_trading_enabled(),
            "time": int(time.time()),
        }

    if not any(getattr(route, "path", None) == "/health"
               and "GET" in (getattr(route, "methods", None) or ())
               for route in application.routes):
        application.get("/health")(health)

    # API routes live in app.api.routes (separate package/task). Include
    # them when present; the backend must still boot without them.
    try:
        from .api.routes import router as api_router  # type: ignore

        application.include_router(api_router)
    except Exception:
        try:
            from app.api.routes import router as api_router  # type: ignore

            application.include_router(api_router)
        except Exception:
            api_router = None  # routes package not built yet / no router

    _wire_gateway_client()

    @application.websocket("/ws/xauusd")
    async def ws_xauusd(websocket: "WebSocket") -> None:  # type: ignore[valid-type]
        """Stub bar broadcaster.

        Sends a hello frame, then streams demo bars (marked stub=true)
        roughly every second until the client disconnects. Incoming
        text frames are treated as subscribe/ping messages and answered
        with a small ack so front-end clients can keep the socket warm.
        """
        await websocket.accept()
        _ws_clients.add(websocket)
        try:
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "hello",
                        "symbol": "XAUUSD",
                        "mode": "LIVE" if live_trading_enabled() else "DRY_RUN",
                        "stub": True,
                    }
                )
            )
            stream = _demo_bar_stream("XAUUSD")

            async def _sender() -> None:
                for bar in stream:
                    await websocket.send_text(
                        json.dumps({"type": "bar", "data": bar})
                    )
                    await asyncio.sleep(1.0)

            sender_task = asyncio.create_task(_sender())
            try:
                while True:
                    message = await websocket.receive_text()
                    await websocket.send_text(
                        json.dumps({"type": "ack", "echo": message})
                    )
            finally:
                sender_task.cancel()
        except WebSocketDisconnect:  # type: ignore[misc]
            pass
        except Exception:
            pass
        finally:
            _ws_clients.discard(websocket)

    return application


app = create_app()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main() -> None:
    if not FASTAPI_AVAILABLE:
        print(
            "fastapi is not installed, so the HTTP server cannot start.\n"
            "Install the backend dependencies with:\n"
            "    pip install -r backend/requirements.txt\n"
            "The backtest engine, strategies and tests work without "
            "fastapi (pandas/numpy/stdlib only)."
        )
        raise SystemExit(1)
    try:
        import uvicorn
    except Exception:
        print(
            "uvicorn is not installed. Install it with:\n"
            "    pip install -r backend/requirements.txt"
        )
        raise SystemExit(1)
    host = os.environ.get("GOLDQUANT_HOST", "127.0.0.1")
    port = int(os.environ.get("GOLDQUANT_PORT", "8000"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
