"""
Central configuration for gold-quant-app.

Single source of truth for environment-driven settings.

Safety rules encoded here (non-negotiable):
  * Default mode is PAPER / DRY_RUN.
  * Live trading is allowed ONLY when BOTH conditions hold:
        GOLDQUANT_LIVE=1  (environment)
        AND GOLDQUANT_MASTER_LIVE_ENABLED=1  (app master switch)
    If either is missing/false, ``is_live`` is False and executors must
    refuse live sends.
  * No credentials are ever hardcoded. MT5 server / login / password /
    terminal path are read from environment variables ONLY. This module
    contains env-var *names* and non-secret defaults, never secret values.
  * Every order must have a hard stop-loss and lot is capped — the risk
    defaults mirrored here match ``RiskConfig`` in ``risk_manager.py``:
        daily_loss_limit_pct=3.0, max_positions=3, max_total_lot=0.03,
        default_lot=0.01, hard_max_lot=0.03, max_spread_points=350,
        point=0.01

Only stdlib is used so this module imports anywhere (tests, backtest,
gateway) without FastAPI / pydantic / python-dotenv installed.
A tiny .env loader is included for local development convenience;
in production, real environment variables take precedence.
"""

from __future__ import annotations

import os
import math
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths (derived from this file, overridable via env)
# ---------------------------------------------------------------------------
# config.py lives at:  backend/app/core/config.py
_CORE_DIR = Path(__file__).resolve().parent          # backend/app/core
_APP_DIR = _CORE_DIR.parent                          # backend/app
_BACKEND_DIR = _APP_DIR.parent                       # backend/
PROJECT_ROOT = _BACKEND_DIR.parent                   # gold-quant-app/


def _load_dotenv() -> None:
    """Minimal .env loader (stdlib only).

    Looks for ``.env`` in PROJECT_ROOT and BACKEND_DIR. Existing real
    environment variables are never overwritten. Lines are ``KEY=VALUE``;
    ``#`` comments and blank lines are ignored; surrounding quotes are
    stripped. Malformed lines are skipped silently — config must never
    crash the app because of a stray line in a local .env file.
    """
    for candidate in (PROJECT_ROOT / ".env", _BACKEND_DIR / ".env"):
        try:
            if not candidate.is_file():
                continue
            for raw in candidate.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
        except OSError:
            continue


_load_dotenv()


# ---------------------------------------------------------------------------
# Env helpers
# ---------------------------------------------------------------------------

def _env_str(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None or value == "" else value.strip()


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Sub-configs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MT5Config:
    """MT5 connection settings — values come from env ONLY.

    Env var names (no values are ever stored in code):
        GOLDQUANT_MT5_SERVER          broker server name
        GOLDQUANT_MT5_LOGIN           account login (integer)
        GOLDQUANT_MT5_PASSWORD        account password (secret)
        GOLDQUANT_MT5_TERMINAL_PATH   path to terminal64.exe (optional)
        GOLDQUANT_MT5_TIMEOUT_MS      connection timeout, ms
        GOLDQUANT_MT5_PORTABLE        1 = portable terminal mode
    """

    server: str = ""
    login: int = 0
    password: str = ""  # env only — never log / never repr (see __repr__)
    terminal_path: str = ""
    timeout_ms: int = 60_000
    portable: bool = False

    def __repr__(self) -> str:  # never leak the password
        password = "'***'" if self.password else "'<unset>'"
        return (
            f"MT5Config(server={self.server!r}, login={self.login!r}, "
            f"password={password}, "
            f"terminal_path={self.terminal_path!r}, "
            f"timeout_ms={self.timeout_ms!r}, portable={self.portable!r})"
        )

    @property
    def is_configured(self) -> bool:
        """True when the minimum env needed to attempt a login exists."""
        return bool(self.server and self.login)

    @classmethod
    def from_env(cls) -> "MT5Config":
        return cls(
            server=_env_str("GOLDQUANT_MT5_SERVER", ""),
            login=_env_int("GOLDQUANT_MT5_LOGIN", 0),
            password=_env_str("GOLDQUANT_MT5_PASSWORD", ""),
            terminal_path=_env_str("GOLDQUANT_MT5_TERMINAL_PATH", ""),
            timeout_ms=_env_int("GOLDQUANT_MT5_TIMEOUT_MS", 60_000),
            portable=_env_bool("GOLDQUANT_MT5_PORTABLE", False),
        )


@dataclass(frozen=True)
class RiskDefaults:
    """Defaults mirrored 1:1 with RiskConfig in risk_manager.py.

    Kept as plain data here so config has no import dependency on the
    risk module (avoids circular imports). ``risk_manager.RiskConfig``
    remains the enforcement object; these values seed it.
    """

    daily_loss_limit_pct: float = 3.0
    max_positions: int = 3
    max_total_lot: float = 0.03
    default_lot: float = 0.01
    hard_max_lot: float = 0.03
    max_spread_points: int = 350
    point: float = 0.01

    def __post_init__(self) -> None:
        """Keep environment and direct Settings construction within hard limits."""
        numeric = ("daily_loss_limit_pct", "max_total_lot", "default_lot",
                   "hard_max_lot", "point")
        for name in numeric:
            try:
                value = float(getattr(self, name))
            except (TypeError, ValueError):
                raise ValueError(f"risk.{name} must be a finite number") from None
            if not math.isfinite(value):
                raise ValueError(f"risk.{name} must be a finite number")
            object.__setattr__(self, name, value)
        try:
            spread = float(self.max_spread_points)
            positions = float(self.max_positions)
        except (TypeError, ValueError):
            raise ValueError("risk spread and position limits must be integers") from None
        if not math.isfinite(spread) or not spread.is_integer() or \
                not math.isfinite(positions) or not positions.is_integer():
            raise ValueError("risk spread and position limits must be finite integers")
        object.__setattr__(self, "max_spread_points", int(spread))
        object.__setattr__(self, "max_positions", int(positions))
        if self.daily_loss_limit_pct <= 0:
            raise ValueError("risk.daily_loss_limit_pct must be positive")
        if not 0 < self.hard_max_lot <= 0.03:
            raise ValueError("risk.hard_max_lot cannot exceed 0.03")
        if not 0 < self.default_lot <= self.hard_max_lot:
            raise ValueError("risk.default_lot must fit within hard_max_lot")
        if not 0 < self.max_total_lot <= 0.03:
            raise ValueError("risk.max_total_lot cannot exceed 0.03")
        if self.default_lot > self.max_total_lot:
            raise ValueError("risk.default_lot cannot exceed max_total_lot")
        if not 1 <= self.max_positions:
            raise ValueError("risk.max_positions must be positive")
        if not 0 <= self.max_spread_points <= 350:
            raise ValueError("risk.max_spread_points cannot exceed 350")
        if self.point <= 0:
            raise ValueError("risk.point must be positive")

    @classmethod
    def from_env(cls) -> "RiskDefaults":
        return cls(
            daily_loss_limit_pct=_env_float("GOLDQUANT_DAILY_LOSS_LIMIT_PCT", 3.0),
            max_positions=_env_int("GOLDQUANT_MAX_POSITIONS", 3),
            max_total_lot=_env_float("GOLDQUANT_MAX_TOTAL_LOT", 0.03),
            default_lot=_env_float("GOLDQUANT_DEFAULT_LOT", 0.01),
            hard_max_lot=_env_float("GOLDQUANT_HARD_MAX_LOT", 0.03),
            max_spread_points=_env_int("GOLDQUANT_MAX_SPREAD_POINTS", 350),
            point=_env_float("GOLDQUANT_POINT", 0.01),
        )


@dataclass(frozen=True)
class BacktestDefaults:
    """Defaults mirrored with run_backtest() in backtest/engine.py."""

    initial_balance: float = 10000.0
    lot: float = 0.01
    spread_price: float = 0.30
    slippage_price: float = 0.05
    cost_per_trade: float = 0.36
    contract_size: float = 100.0  # XAUUSD: 1.0 lot = 100 oz

    @classmethod
    def from_env(cls) -> "BacktestDefaults":
        return cls(
            initial_balance=_env_float("GOLDQUANT_BT_INITIAL_BALANCE", 10000.0),
            lot=_env_float("GOLDQUANT_DEFAULT_LOT", 0.01),
            spread_price=_env_float("GOLDQUANT_BT_SPREAD_PRICE", 0.30),
            slippage_price=_env_float("GOLDQUANT_BT_SLIPPAGE_PRICE", 0.05),
            cost_per_trade=_env_float("GOLDQUANT_BT_COST_PER_TRADE", 0.36),
            contract_size=_env_float("GOLDQUANT_CONTRACT_SIZE", 100.0),
        )


# ---------------------------------------------------------------------------
# Main settings
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of all app settings (built by ``get_settings``)."""

    # --- trading mode / safety -------------------------------------------
    # GOLDQUANT_LIVE=1 is necessary but NOT sufficient for live trading.
    live_env: bool = False                # GOLDQUANT_LIVE
    master_live_enabled: bool = False     # GOLDQUANT_MASTER_LIVE_ENABLED
    dry_run: bool = True                  # GOLDQUANT_DRY_RUN (default True)

    # --- instrument --------------------------------------------------------
    symbol: str = "XAUUSD"                # GOLDQUANT_SYMBOL
    timeframe: str = "M5"                 # GOLDQUANT_TIMEFRAME

    # --- sub-configs -------------------------------------------------------
    mt5: MT5Config = field(default_factory=MT5Config)
    risk: RiskDefaults = field(default_factory=RiskDefaults)
    backtest: BacktestDefaults = field(default_factory=BacktestDefaults)

    # --- API server ----------------------------------------------------------
    api_host: str = "127.0.0.1"           # GOLDQUANT_API_HOST
    api_port: int = 8000                  # GOLDQUANT_API_PORT

    # --- paths ---------------------------------------------------------------
    data_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data")
    log_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "logs")
    # Read-only reference dataset (NEVER modified / never imported from):
    reference_data_path: str = ""         # GOLDQUANT_REFERENCE_DATA_PATH

    # ------------------------------------------------------------------
    @property
    def is_live(self) -> bool:
        """True ONLY when live is explicitly enabled in both places
        and dry-run is off. This is the single gate executors must check
        (in addition to their own GOLDQUANT_LIVE env check)."""
        return bool(self.live_env and self.master_live_enabled and not self.dry_run)

    @property
    def mode(self) -> str:
        return "LIVE" if self.is_live else "DRY_RUN"

    @property
    def default_lot(self) -> float:
        return self.risk.default_lot

    @property
    def hard_max_lot(self) -> float:
        return self.risk.hard_max_lot

    def ensure_dirs(self) -> None:
        """Create data/log directories if missing (safe, idempotent)."""
        for path in (self.data_dir, self.log_dir):
            Path(path).mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = _env_str("GOLDQUANT_DATA_DIR", "")
        log_dir = _env_str("GOLDQUANT_LOG_DIR", "")
        # DRY_RUN defaults to True; GOLDQUANT_LIVE=1 alone must not flip
        # it — the operator disables dry-run explicitly if ever needed,
        # and even then is_live still requires the master switch.
        dry_run_raw = os.environ.get("GOLDQUANT_DRY_RUN")
        dry_run = True if dry_run_raw is None else _env_bool("GOLDQUANT_DRY_RUN", True)
        return cls(
            # The environment live key is deliberately literal: only the
            # exact value "1" satisfies the live gate, matching the executor.
            live_env=os.environ.get("GOLDQUANT_LIVE", "") == "1",
            master_live_enabled=_env_bool("GOLDQUANT_MASTER_LIVE_ENABLED", False),
            dry_run=dry_run,
            symbol=_env_str("GOLDQUANT_SYMBOL", "XAUUSD") or "XAUUSD",
            timeframe=_env_str("GOLDQUANT_TIMEFRAME", "M5") or "M5",
            mt5=MT5Config.from_env(),
            risk=RiskDefaults.from_env(),
            backtest=BacktestDefaults.from_env(),
            api_host=_env_str("GOLDQUANT_API_HOST", "127.0.0.1"),
            api_port=_env_int("GOLDQUANT_API_PORT", 8000),
            data_dir=Path(data_dir) if data_dir else PROJECT_ROOT / "data",
            log_dir=Path(log_dir) if log_dir else PROJECT_ROOT / "logs",
            reference_data_path=_env_str("GOLDQUANT_REFERENCE_DATA_PATH", ""),
        )


# Backwards/alias name used across the codebase in early drafts.
AppConfig = Settings
Config = Settings


def get_settings() -> Settings:
    """Build a fresh Settings snapshot from the current environment.

    Intentionally NOT cached: tests and the gateway re-read env after
    changing it, and a stale cached LIVE flag would be a safety hazard.
    Callers that need a stable snapshot keep the returned object.
    """
    return Settings.from_env()


def get_config() -> Settings:
    """Alias for get_settings()."""
    return get_settings()


def is_live_trading_allowed(settings: Settings | None = None) -> bool:
    """Convenience gate: env GOLDQUANT_LIVE=1 AND master switch AND
    dry-run off. Executors must still perform their own env check."""
    s = settings if settings is not None else get_settings()
    return s.is_live


# Module-level snapshot for simple ``from .config import settings`` use.
# Prefer get_settings() anywhere the live/dry-run state matters.
settings = get_settings()
CONFIG = settings

__all__ = [
    "PROJECT_ROOT",
    "MT5Config",
    "RiskDefaults",
    "BacktestDefaults",
    "Settings",
    "AppConfig",
    "Config",
    "get_settings",
    "get_config",
    "is_live_trading_allowed",
    "settings",
    "CONFIG",
]
