"""User strategy registry for gold-quant-app (Package 46: intake pipeline).

The owner hands over his own indicator strategies (Pine Script source,
plain-text rules, screenshots, .mq5 files — any format). Luna archives the
original untouched under ``user-strategies/originals/`` and writes the
Python version into the ``user_lib`` package next to this module:

    backend/app/strategies/user_lib/<strategy_key>.py

This loader discovers those modules, validates each strategy class
against the project contract, and exposes them in exactly the same shape
as the built-in ``strategies/registry.py``::

    USER_STRATEGIES: key -> {
        "name":           human-readable strategy name,
        "cls":            strategy class (subclass of BaseStrategy),
        "magic":          unique MT5 magic number (>= 52001),
        "default_params": dict of default parameters,
        "param_grid":     dict param -> list of candidate values,
        "description":    description (Chinese preferred),
    }

Contract enforced for every user strategy (see ``strategies/base.py``):

- the class subclasses ``BaseStrategy`` and *overrides* ``generate_signals``;
- ``generate_signals(df)`` returns a DataFrame with the columns
  ``signal`` / ``sl_price`` / ``tp_price`` (same length as the input);
- ``signal`` values are only -1 / 0 / 1;
- every non-zero signal row carries a valid hard stop-loss
  (``sl_price`` present and > 0) — no SL, no registration.

Magic numbers: user strategies start at 52001. A strategy's magic is
``52001 + <its index in the sorted list of candidate files>`` — the slot
is reserved by file position, so a temporarily broken module does NOT
renumber the strategies after it, and fixing the file restores its own
magic. Built-in strategies live at 51001+, so there is never a collision.

Failure policy: a broken user module (import error, wrong shape, failing
smoke run, missing hard SL, ...) is SKIPPED and the reason is recorded in
``LOAD_ERRORS`` (full traceback in ``LOAD_TRACEBACKS``). Loading user
strategies never crashes the app and never touches the built-in registry.

Safety: this module only imports and smoke-tests strategy classes on
synthetic data. It never places orders, never reads credentials, and
never imports anything from ~/workspace/mt5-trader.
"""
from __future__ import annotations

import copy
import importlib
import importlib.util
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

__all__ = [
    "USER_STRATEGIES",
    "LOAD_ERRORS",
    "LOAD_TRACEBACKS",
    "FIRST_USER_MAGIC",
    "USER_LIB_DIR",
    "load_user_strategies",
    "reload_user_strategies",
    "get_user_strategy",
    "create_user_strategy",
    "list_user_strategies",
]

#: First magic number handed out to user-provided strategies.
FIRST_USER_MAGIC: int = 52001

#: Directory scanned for user strategy modules.
USER_LIB_DIR: Path = Path(__file__).resolve().parent / "user_lib"

_REQUIRED_COLUMNS = ("signal", "sl_price", "tp_price")
_SMOKE_BARS = 300


# ---------------------------------------------------------------------------
# BaseStrategy resolution (defensive: several plausible import paths)
# ---------------------------------------------------------------------------

def _load_base_strategy():
    """Return the project's BaseStrategy class, or None if unavailable."""
    candidates: List[str] = []
    if __package__:
        candidates.append(f"{__package__}.base")
    candidates += [
        "backend.app.strategies.base",
        "app.strategies.base",
        "base",
    ]
    seen = set()
    for dotted in candidates:
        if dotted in seen:
            continue
        seen.add(dotted)
        try:
            module = importlib.import_module(dotted)
        except Exception:
            continue
        cls = getattr(module, "BaseStrategy", None)
        if isinstance(cls, type):
            return cls
    return None


BaseStrategy = _load_base_strategy()


# ---------------------------------------------------------------------------
# Module discovery / import
# ---------------------------------------------------------------------------

def _candidate_files() -> List[Path]:
    """User strategy module files, sorted by filename.

    Files whose name starts with an underscore are skipped by design:
    ``__init__.py`` (package marker) and ``_TEMPLATE.py`` (the fill-in
    template) are never registered as strategies.
    """
    if not USER_LIB_DIR.is_dir():
        return []
    files = []
    for path in sorted(USER_LIB_DIR.glob("*.py")):
        if path.name.startswith("_"):
            continue
        files.append(path)
    return files


def _import_user_module(stem: str, path: Path):
    """Import one user_lib module, trying package paths then file loading."""
    errors: List[str] = []
    candidates: List[str] = []
    if __package__:
        candidates.append(f"{__package__}.user_lib.{stem}")
    candidates.append(f"backend.app.strategies.user_lib.{stem}")
    candidates.append(f"app.strategies.user_lib.{stem}")
    importlib.invalidate_caches()
    # A rescan must pick up edits to an existing user file.
    for dotted in candidates:
        sys.modules.pop(dotted, None)
    seen = set()
    for dotted in candidates:
        if dotted in seen:
            continue
        seen.add(dotted)
        try:
            return importlib.import_module(dotted)
        except Exception as exc:  # try the next path / file loading
            errors.append(f"{dotted}: {type(exc).__name__}: {exc}")

    # Last resort: load straight from the file. The strategies directory
    # and the user_lib directory go on sys.path so the template's fallback
    # imports (``from base import ...`` / ``from ..base import ...`` after
    # the relative form fails) can resolve.
    strategies_dir = str(USER_LIB_DIR.parent)
    user_lib_dir = str(USER_LIB_DIR)
    added = [p for p in (strategies_dir, user_lib_dir) if p not in sys.path]
    for p in added:
        sys.path.insert(0, p)
    try:
        sys.modules.pop(f"goldquant_user_lib.{stem}", None)
        spec = importlib.util.spec_from_file_location(
            f"goldquant_user_lib.{stem}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot build import spec for {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    except Exception as exc:
        sys.modules.pop(f"goldquant_user_lib.{stem}", None)
        errors.append(f"file-load: {type(exc).__name__}: {exc}")
        raise ImportError("; ".join(errors)) from exc
    finally:
        for p in added:
            try:
                sys.path.remove(p)
            except ValueError:
                pass


# ---------------------------------------------------------------------------
# Class resolution / metadata
# ---------------------------------------------------------------------------

def _resolve_class(module, stem: str):
    """Find the strategy class in a user module.

    Order: explicit ``STRATEGY_CLASS`` module attribute, then classes
    defined in the module itself (``__module__`` matches) that subclass
    BaseStrategy / are named ``*Strategy``. BaseStrategy itself and
    imported classes are ignored. If several qualify, the first in
    alphabetical order wins — the template tells the owner: one strategy
    class per file, or set ``STRATEGY_CLASS``.
    """
    explicit = getattr(module, "STRATEGY_CLASS", None)
    if isinstance(explicit, type):
        return explicit
    found = []
    for attr_name in dir(module):
        if attr_name == "BaseStrategy":
            continue
        obj = getattr(module, attr_name, None)
        if not isinstance(obj, type):
            continue
        if getattr(obj, "__module__", None) != module.__name__:
            continue  # imported class, not defined in this file
        if BaseStrategy is not None and issubclass(obj, BaseStrategy):
            found.append(obj)
        elif attr_name.endswith("Strategy"):
            found.append(obj)
    if not found:
        return None
    found.sort(key=lambda c: c.__name__)
    return found[0]


def _module_or_class_dict(module, cls, *attr_names) -> Optional[dict]:
    for source_owner in (cls, module):
        for attr in attr_names:
            value = getattr(source_owner, attr, None)
            if isinstance(value, dict) and value:
                return copy.deepcopy(value)
    return None


def _strategy_name(module, cls, stem: str) -> str:
    for value in (getattr(cls, "name", None),
                  getattr(module, "STRATEGY_NAME", None),
                  getattr(module, "NAME", None)):
        if isinstance(value, str) and value.strip() and value != "base":
            return value.strip()
    return stem.replace("_", " ").title()


def _strategy_description(module, cls, stem: str) -> str:
    for value in (getattr(cls, "description", None),
                  getattr(module, "DESCRIPTION", None)):
        if isinstance(value, str) and value.strip() \
                and value != getattr(BaseStrategy, "description", None):
            return value.strip()
    doc = (module.__doc__ or "").strip().splitlines()
    if doc and doc[0].strip():
        return doc[0].strip()
    return (f"用户提供的策略（{stem}），由 Luna 按原文编写进 user_lib；"
            f"原文未改动地存档于 user-strategies/originals/。")


# ---------------------------------------------------------------------------
# Contract validation (including a synthetic-data smoke run)
# ---------------------------------------------------------------------------

def _smoke_frame():
    """Deterministic synthetic OHLC bars for the validation smoke run."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(42)
    n = _SMOKE_BARS
    steps = rng.normal(0.0, 1.5, n) + np.linspace(0.0, 0.05, n)
    close = 2000.0 + np.cumsum(steps)
    open_ = np.concatenate([[close[0]], close[:-1]])
    high = np.maximum(open_, close) + rng.uniform(0.1, 1.2, n)
    low = np.minimum(open_, close) - rng.uniform(0.1, 1.2, n)
    times = pd.date_range("2024-01-01 08:00", periods=n, freq="5min")
    return pd.DataFrame({
        "time": times,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": np.full(n, 100.0),
    })


def _instantiate(cls, magic: int, default_params: dict):
    """Instantiate a user strategy class following the BaseStrategy API."""
    attempts = (
        {"magic_number": magic, "symbol": "XAUUSD",
         "params": copy.deepcopy(default_params)},
        {"magic_number": magic},
        {},
    )
    last_exc: Optional[Exception] = None
    for kwargs in attempts:
        try:
            if kwargs:
                return cls(**kwargs)
            return cls(magic)
        except TypeError as exc:
            last_exc = exc
            continue
    raise TypeError(f"cannot instantiate {cls.__name__}: {last_exc}")


def _validate_strategy(cls, magic: int, default_params: dict) -> None:
    """Raise ValueError/TypeError with a clear reason if `cls` breaks the
    BaseStrategy contract. Returns None when the class is acceptable."""
    if BaseStrategy is None:
        raise RuntimeError(
            "BaseStrategy is unavailable; cannot validate user strategies")
    if not issubclass(cls, BaseStrategy):
        raise TypeError(f"{cls.__name__} does not subclass BaseStrategy")
    if cls.generate_signals is BaseStrategy.generate_signals:
        raise TypeError(f"{cls.__name__} does not override generate_signals()")

    try:
        import numpy as np
        import pandas as pd
    except Exception as exc:  # pandas is a hard project dependency
        raise RuntimeError(f"numeric dependencies unavailable for validation: {exc}")

    instance = _instantiate(cls, magic, default_params)
    try:
        instance_magic = int(getattr(instance, "magic_number", None))
    except (TypeError, ValueError, OverflowError):
        instance_magic = None
    if instance_magic != int(magic):
        raise ValueError(f"{cls.__name__} did not retain assigned magic {magic}")

    frame = _smoke_frame()
    input_frame = frame.copy(deep=True)
    input_snapshot = input_frame.copy(deep=True)
    result = instance.generate_signals(input_frame)
    if not isinstance(result, pd.DataFrame):
        raise TypeError(
            f"generate_signals() returned {type(result).__name__}, "
            f"expected a pandas DataFrame")
    if len(result) != len(frame):
        raise ValueError(
            f"generate_signals() returned {len(result)} rows for "
            f"{len(frame)} input bars (lengths must match)")
    if not result.index.equals(frame.index):
        raise ValueError("generate_signals() changed the input index")
    if not input_frame.equals(input_snapshot):
        raise ValueError("generate_signals() mutated its input DataFrame")
    missing_input = [column for column in frame.columns
                     if column not in result.columns]
    if missing_input:
        raise ValueError(
            f"generate_signals() dropped input columns: {missing_input}")
    changed_input = [column for column in frame.columns
                     if not result[column].equals(frame[column])]
    if changed_input:
        raise ValueError(
            f"generate_signals() changed input columns: {changed_input}")
    missing = [c for c in _REQUIRED_COLUMNS if c not in result.columns]
    if missing:
        raise ValueError(
            f"generate_signals() output is missing columns: {missing} "
            f"(required: {list(_REQUIRED_COLUMNS)})")

    signals = pd.to_numeric(result["signal"], errors="coerce")
    if signals.isna().any():
        raise ValueError("signal column contains non-numeric values")
    if not np.isfinite(signals.to_numpy(dtype=float)).all():
        raise ValueError("signal column contains non-finite values")
    bad_values = sorted(set(signals.unique()) - {-1, 0, 1})
    if bad_values:
        raise ValueError(
            f"signal values must be in {{-1, 0, 1}}, found {bad_values}")

    active = signals != 0
    if active.any():
        sl = pd.to_numeric(result.loc[active, "sl_price"], errors="coerce")
        if (~np.isfinite(sl)).any() or (sl <= 0).any():
            raise ValueError(
                "signal rows without a valid hard stop-loss (sl_price "
                "must be present and > 0 on every signal row)")
        close = pd.to_numeric(result.loc[active, "close"], errors="coerce")
        active_signals = signals.loc[active]
        wrong_side = (((active_signals == 1) & (sl >= close))
                      | ((active_signals == -1) & (sl <= close)))
        if (~np.isfinite(close)).any() or wrong_side.any():
            raise ValueError(
                "signal rows must carry a hard stop-loss on the losing side "
                "of close")


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

#: key -> {name, cls, magic, default_params, param_grid, description}
USER_STRATEGIES: Dict[str, Dict[str, Any]] = {}

#: key (module stem) -> human-readable reason the module was skipped.
LOAD_ERRORS: Dict[str, str] = {}

#: key (module stem) -> full traceback string, for debugging.
LOAD_TRACEBACKS: Dict[str, str] = {}


def load_user_strategies() -> Dict[str, Dict[str, Any]]:
    """(Re)scan user_lib, validate every candidate, rebuild the registry.

    Never raises: every per-module failure lands in ``LOAD_ERRORS``.
    The module-level ``USER_STRATEGIES`` / ``LOAD_ERRORS`` /
    ``LOAD_TRACEBACKS`` dicts are updated in place.
    """
    strategies: Dict[str, Dict[str, Any]] = {}
    errors: Dict[str, str] = {}
    tracebacks: Dict[str, str] = {}

    try:
        candidate_files = _candidate_files()
    except Exception as exc:
        USER_STRATEGIES.clear()
        LOAD_ERRORS.clear()
        LOAD_TRACEBACKS.clear()
        LOAD_ERRORS["__scan__"] = f"{type(exc).__name__}: {exc}"
        LOAD_TRACEBACKS["__scan__"] = traceback.format_exc()
        return USER_STRATEGIES

    for index, path in enumerate(candidate_files):
        stem = path.stem
        # Reserved slot: file position decides the magic, success or not,
        # so one broken file never renumbers the strategies after it.
        magic = {"ultra_b": 52001, "pro_dyn_g2_causal": 52002,
                 "ai_dispatch_v2": 52005, "fixed_round3": 52006}.get(stem, 52100 + index)
        try:
            module = _import_user_module(stem, path)
            cls = _resolve_class(module, stem)
            if cls is None:
                raise TypeError(
                    "no strategy class found in module (define a "
                    "BaseStrategy subclass named *Strategy, or set "
                    "STRATEGY_CLASS)")
            default_params = _module_or_class_dict(
                module, cls, "default_params", "DEFAULT_PARAMS") or {}
            param_grid = _module_or_class_dict(
                module, cls, "param_grid", "PARAM_GRID") or {}
            _validate_strategy(cls, magic, default_params)
        except Exception as exc:
            errors[stem] = f"{type(exc).__name__}: {exc}"
            tracebacks[stem] = traceback.format_exc()
            continue
        strategies[stem] = {
            "name": _strategy_name(module, cls, stem),
            "cls": cls,
            "magic": magic,
            "default_params": default_params,
            "param_grid": param_grid,
            "description": _strategy_description(module, cls, stem),
        }

    USER_STRATEGIES.clear()
    USER_STRATEGIES.update(strategies)
    LOAD_ERRORS.clear()
    LOAD_ERRORS.update(errors)
    LOAD_TRACEBACKS.clear()
    LOAD_TRACEBACKS.update(tracebacks)
    return USER_STRATEGIES


def reload_user_strategies() -> Dict[str, Dict[str, Any]]:
    """Alias for load_user_strategies(): rescan after files change."""
    return load_user_strategies()


# ---------------------------------------------------------------------------
# Convenience helpers (mirroring strategies/registry.py)
# ---------------------------------------------------------------------------

def get_user_strategy(key: str) -> Dict[str, Any]:
    """Return the USER_STRATEGIES entry for `key` (KeyError if unknown)."""
    if key not in USER_STRATEGIES:
        note = LOAD_ERRORS.get(key)
        extra = f" (load error: {note})" if note else ""
        raise KeyError(f"unknown user strategy: {key!r}{extra}")
    return USER_STRATEGIES[key]


def create_user_strategy(key: str, params: Optional[dict] = None,
                         symbol: str = "XAUUSD"):
    """Instantiate a registered user strategy with its assigned magic.

    Caller-supplied `params` are merged over the entry's default_params.
    """
    entry = get_user_strategy(key)
    merged: Dict[str, Any] = copy.deepcopy(entry["default_params"])
    if params:
        merged.update(params)
    return entry["cls"](magic_number=int(entry["magic"]), symbol=symbol,
                        params=merged)


def list_user_strategies() -> List[Dict[str, Any]]:
    """Serializable summary of the user registry (no class objects)."""
    out: List[Dict[str, Any]] = []
    for key, entry in USER_STRATEGIES.items():
        out.append({
            "key": key,
            "name": entry["name"],
            "magic": entry["magic"],
            "default_params": copy.deepcopy(entry["default_params"]),
            "param_grid": copy.deepcopy(entry["param_grid"]),
            "description": entry["description"],
            "source": "user",
        })
    return out


# Load on import; failures are recorded, never raised.
load_user_strategies()


# Owner intake: ULTRA-B remains visible for research, never auto-enabled.
# Keep the normal discovery/validation path, including on explicit reloads.
_load_user_strategies_discovered = load_user_strategies
_candidate_files_by_name = _candidate_files


def _candidate_files() -> List[Path]:
    # Reserve the owner's explicit 52001 slot before allocating other intakes.
    return sorted(_candidate_files_by_name(),
                  key=lambda path: (path.stem != "ultra_b", path.name))


def load_user_strategies() -> Dict[str, Dict[str, Any]]:
    registry = _load_user_strategies_discovered()
    if "ultra_b" in registry:
        entry = registry["ultra_b"]
        if any(key != "ultra_b" and item["magic"] == 52001
               for key, item in registry.items()):
            # Do not silently give another strategy the owner's pinned magic.
            registry.pop("ultra_b")
            LOAD_ERRORS["ultra_b"] = "ULTRA-B requires reserved magic 52001; slot already occupied"
        else:
            entry.update(name="ULTRA-B 红线", magic=52001,
                         lifecycle="observe", enabled=False, port_status="PARTIAL")
    return registry


load_user_strategies()


# Owner intake: pin the causal yellow line without changing other registrations.
# The preceding ULTRA-B loader owns its separate 52001 reservation.
_load_user_strategies_before_pro_dyn_g2_causal = load_user_strategies


def load_user_strategies() -> Dict[str, Dict[str, Any]]:
    registry = _load_user_strategies_before_pro_dyn_g2_causal()
    key = "pro_dyn_g2_causal"
    if key in registry:
        if any(other != key and entry["magic"] == 52002
               for other, entry in registry.items()):
            registry.pop(key)
            LOAD_ERRORS[key] = "PRO-DYN causal G2 requires reserved magic 52002; slot already occupied"
        else:
            registry[key].update(name="PRO-DYN+G2 因果版（黄线）", magic=52002,
                                 lifecycle="observe", enabled=False,
                                 port_status="PARTIAL")
    return registry


load_user_strategies()


# Browser-only experimental modules: disabled backend observation records.
_load_before_dispatch_observers = load_user_strategies

def load_user_strategies() -> Dict[str, Dict[str, Any]]:
    registry = _load_before_dispatch_observers()
    for key, magic, name in (("ai_dispatch_v2", 52005, "AI Dispatch v2 / PAPER"),
                             ("fixed_round3", 52006, "Fixed Round-3 / PAPER")):
        if key in registry:
            if any(other != key and entry["magic"] == magic for other, entry in registry.items()):
                registry.pop(key)
                LOAD_ERRORS[key] = f"Reserved browser observation magic {magic} occupied"
            else:
                registry[key].update(name=name, magic=magic, lifecycle="observe",
                                     enabled=False, port_status="BROWSER_PAPER_ONLY")
    return registry

load_user_strategies()
