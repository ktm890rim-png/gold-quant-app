"""API package: route logic for strategies, backtest, mining, risk,
account/positions, panic and auto-trader control.

The heavy lifting lives in :mod:`app.api.routes`, whose handlers are
plain functions testable without fastapi. ``router`` is the FastAPI
``APIRouter`` when fastapi is installed, otherwise ``None``.
"""

try:
    from .routes import (
        HANDLERS,
        auto_trader_status,
        dispatch,
        get_account,
        get_positions,
        get_risk_config,
        get_strategy,
        list_strategies,
        mining_top10,
        panic_close_all,
        pause_auto_trader,
        register_routes,
        router,
        run_backtest_handler,
        set_risk_config,
        start_auto_trader,
    )
except Exception:  # routes module unavailable/broken — keep package importable
    router = None
    HANDLERS = {}

    def register_routes(app):  # type: ignore[no-redef]
        return False

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    "list_strategies",
    "get_strategy",
    "run_backtest_handler",
    "mining_top10",
    "get_risk_config",
    "set_risk_config",
    "get_account",
    "get_positions",
    "panic_close_all",
    "start_auto_trader",
    "pause_auto_trader",
    "auto_trader_status",
]
