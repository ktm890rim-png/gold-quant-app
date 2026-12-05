"""Core package for gold-quant-app: config, risk management, scheduling
and the fully-automatic trader.

Default mode is PAPER / DRY_RUN. Live trading requires the environment
variable GOLDQUANT_LIVE=1 plus the in-app master switch; see
app.core.config for the full safety rules.
"""

try:
    from .config import Settings, get_settings  # noqa: F401
except Exception:  # pragma: no cover - package import must never hard-fail
    Settings = None  # type: ignore[assignment]
    get_settings = None  # type: ignore[assignment]

__all__ = ["Settings", "get_settings"]
