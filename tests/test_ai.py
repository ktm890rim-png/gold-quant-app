"""Tests for the AI layer (TASK_BOARD_40.md, packages 53-54 and 57).

Covered, WITHOUT any network access or real AI call:

- ``app.ai.providers`` — ``providers_from_env()``: with every AI-related
  environment variable cleared, the Grok and generic/OpenAI-compatible
  providers must report *unavailable* (or be absent) and the call must not
  raise. Keys are read from env only; unconfigured providers disable
  themselves quietly.
- Provider interface — a provider exposes a ``name``, an availability flag
  (``available`` / ``enabled`` / ``is_available()``) and a text completion
  entry point (``complete`` / ``chat`` / ``generate`` / ``ask``). The tests
  use a :class:`FakeProvider` implementing that interface and returning
  canned text; it counts its own calls.
- ``app.ai.analyst`` — ``Analyst``: ``analyze(...)`` assembles market
  context, calls the provider, and parses the reply into a structured
  analysis carrying at least ``trend``, ``confidence``, ``verdict`` and
  ``suggestion``. Identical context (same last-bar time) must be served
  from cache — the provider is called only once. A minimum interval
  between provider calls (rate limit) must be respected. Malformed
  (non-JSON) provider output must be handled gracefully: the analysis is
  marked ``parse_failed`` and nothing raises.
- ``ai_gate`` — the optional AI confirmation gate with modes:
  ``off`` (never blocks), ``advisory`` (never blocks, advice only) and
  ``confirm`` (blocks a signal whose direction contradicts the AI verdict,
  allows one that agrees).

Like tests/test_indicators.py, the concrete APIs are resolved defensively
(several accepted module / class / function names and call shapes) so the
tests describe the documented behaviour of packages 53-54, not one
private implementation detail. If the ai modules are absent, every test
fails with a clear "ai layer not installed" message instead of a
collection error.

Runs under pytest, or standalone:  python3 tests/test_ai.py
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Import path bootstrap: backend/ on sys.path (same pattern as the other
# test modules in this project).
# ---------------------------------------------------------------------------
_ROOT = Path(__file__).resolve().parents[1]
_BACKEND = _ROOT / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

_MODULE_CACHE: dict = {}


def _load_module(candidates, rel_path):
    """Import a module by dotted name, falling back to file loading."""
    errors = []
    for name in candidates:
        try:
            return importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - collect and try next
            errors.append(f"{name}: {exc!r}")
    path = _BACKEND / rel_path
    if path.exists():
        spec = importlib.util.spec_from_file_location(path.stem + "_gq", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    raise ImportError(
        f"could not import any of {candidates} and {path} does not exist. "
        f"Errors: {errors}"
    )


def _providers_mod():
    if "providers" not in _MODULE_CACHE:
        try:
            _MODULE_CACHE["providers"] = _load_module(
                ["app.ai.providers", "ai.providers"],
                "app/ai/providers.py",
            )
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(
                f"ai layer not installed (app.ai.providers): {exc}"
            ) from exc
    return _MODULE_CACHE["providers"]


def _analyst_mod():
    if "analyst" not in _MODULE_CACHE:
        try:
            _MODULE_CACHE["analyst"] = _load_module(
                ["app.ai.analyst", "ai.analyst"],
                "app/ai/analyst.py",
            )
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(
                f"ai layer not installed (app.ai.analyst): {exc}"
            ) from exc
    return _MODULE_CACHE["analyst"]


# ---------------------------------------------------------------------------
# Synthetic market context
# ---------------------------------------------------------------------------

BAR_T1 = "2026-01-05T12:00:00Z"
BAR_T2 = "2026-01-05T12:05:00Z"

CANNED_JSON = json.dumps(
    {
        "trend": "up",
        "confidence": 0.82,
        "verdict": "long",
        "suggestion": "open_paper",
        "risks": ["medium volatility"],
        "reason": "Trend is up; prefer longs on pullbacks to EMA20.",
    }
)


def make_ohlc(n: int = 60, seed: int = 7) -> pd.DataFrame:
    """Deterministic gold-like OHLCV random walk (M5 bars)."""
    rng = np.random.default_rng(seed)
    steps = rng.normal(0.0, 1.2, n)
    close = 2650.0 + np.cumsum(steps)
    open_ = np.concatenate([[close[0]], close[:-1]])
    spread = np.abs(rng.normal(0.6, 0.3, n))
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.integers(50, 500, n).astype(float)
    times = pd.date_range("2026-01-05 07:05", periods=n, freq="5min", tz="UTC")
    return pd.DataFrame(
        {
            "time": times,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


def make_context(bar_time: str = BAR_T1) -> dict:
    """A rich analysis context; implementations pick what they need.

    The last bar's time is ``bar_time`` under every common key spelling, so
    cache behaviour keyed on the last closed bar is exercised consistently.
    """
    df = make_ohlc()
    bars = [
        {
            "time": str(t),
            "open": float(o),
            "high": float(h),
            "low": float(lo),
            "close": float(c),
            "volume": float(v),
        }
        for t, o, h, lo, c, v in zip(
            df["time"], df["open"], df["high"], df["low"], df["close"],
            df["volume"],
        )
    ]
    bars[-1]["time"] = bar_time
    return {
        "symbol": "XAUUSD",
        "timeframe": "M5",
        "bar_time": bar_time,
        "last_bar_time": bar_time,
        "time": bar_time,
        "bars": bars,
        "df": df,
        "indicators": {"ema20": float(df["close"].tail(20).mean()),
                       "rsi14": 58.0, "atr14": 3.2},
        "positions": [],
        "open_positions": [],
        "signal": {"direction": 1, "action": "BUY"},
    }


# ---------------------------------------------------------------------------
# Fake provider (no network, canned replies, call counting)
# ---------------------------------------------------------------------------

class FakeProvider:
    """Implements the documented provider interface with canned text."""

    name = "fake"
    model = "fake-1"
    available = True
    enabled = True

    def __init__(self, canned: str = CANNED_JSON):
        self.canned = canned
        self.call_count = 0
        self.prompts: list = []

    def is_available(self) -> bool:
        return True

    def _reply(self, prompt=None) -> str:
        self.call_count += 1
        self.prompts.append(prompt)
        return self.canned

    # Every plausible completion entry point delegates to _reply.
    def complete(self, prompt=None, **kwargs):
        return self._reply(prompt)

    def chat(self, messages=None, **kwargs):
        return self._reply(messages)

    def generate(self, prompt=None, **kwargs):
        return self._reply(prompt)

    def ask(self, prompt=None, **kwargs):
        return self._reply(prompt)

    def analyze_text(self, context=None, **kwargs):
        return self._reply(context)

    def __call__(self, prompt=None, **kwargs):
        return self._reply(prompt)


def _make_fake(canned: str = CANNED_JSON) -> FakeProvider:
    """Return a FakeProvider, subclassing the real base class if any."""
    try:
        mod = _providers_mod()
    except AssertionError:
        return FakeProvider(canned)
    base = None
    for name in ("BaseProvider", "AIProvider", "Provider", "LLMProvider"):
        cand = getattr(mod, name, None)
        if isinstance(cand, type):
            base = cand
            break
    if base is None or issubclass(FakeProvider, base):
        return FakeProvider(canned)
    try:
        impl = type("FakeProviderImpl", (FakeProvider, base), {})
        return impl(canned)
    except Exception:  # noqa: BLE001 - duck-typed fake is acceptable
        return FakeProvider(canned)


# ---------------------------------------------------------------------------
# Defensive accessors for results of unknown concrete shape
# ---------------------------------------------------------------------------

def _as_dict(result) -> dict:
    """Normalise an analysis / gate result to a plain dict (best effort)."""
    if result is None:
        return {}
    if isinstance(result, dict):
        out = dict(result)
        for key in ("analysis", "result", "data"):
            inner = out.get(key)
            if isinstance(inner, dict):
                merged = dict(inner)
                merged.update(out)
                return merged
        return out
    if hasattr(result, "to_dict") and callable(result.to_dict):
        try:
            return _as_dict(result.to_dict())
        except Exception:  # noqa: BLE001
            pass
    if hasattr(result, "__dict__"):
        return dict(vars(result))
    return {}


def _field(result, *names):
    """First non-None field among ``names`` (dict key or attribute)."""
    data = _as_dict(result)
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
        val = getattr(result, name, None)
        if val is not None and not callable(val):
            return val
    return None


def _provider_available(provider) -> bool:
    """Availability of one provider entry, whatever shape it takes."""
    if provider is None:
        return False
    if isinstance(provider, bool):
        return provider
    if isinstance(provider, dict):
        for key in ("available", "enabled", "configured", "ok"):
            if key in provider:
                return bool(provider[key])
        inner = provider.get("provider") or provider.get("instance")
        if inner is not None:
            return _provider_available(inner)
        return False
    for attr in ("available", "enabled", "configured", "is_configured"):
        val = getattr(provider, attr, None)
        if isinstance(val, bool):
            return val
    for method in ("is_available", "is_enabled", "available", "enabled"):
        fn = getattr(provider, method, None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:  # noqa: BLE001
                continue
    return False


def _registry_entries(registry) -> dict:
    """Normalise a provider registry to {lowercase-name: entry}."""
    entries: dict = {}
    if registry is None:
        return entries
    if isinstance(registry, dict):
        for key, val in registry.items():
            entries[str(key).lower()] = val
            name = _field(val, "name", "provider_name", "key")
            if name:
                entries.setdefault(str(name).lower(), val)
        return entries
    if isinstance(registry, (list, tuple)):
        for val in registry:
            name = _field(val, "name", "provider_name", "key")
            if name:
                entries[str(name).lower()] = val
        return entries
    return entries


# ---------------------------------------------------------------------------
# providers_from_env: unconfigured providers disable quietly
# ---------------------------------------------------------------------------

AI_ENV_KEYS = [
    "XAI_API_KEY", "GROK_API_KEY", "GROK_BASE_URL", "XAI_BASE_URL",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE",
    "ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "ANTHROPIC_BASE_URL",
    "XINGCHI_API_KEY", "CODEX_API_KEY", "AI_API_KEY", "AI_BASE_URL",
    "GENERIC_AI_API_KEY", "GENERIC_AI_BASE_URL", "LLM_API_KEY",
    "LLM_BASE_URL", "GOLDQUANT_AI_API_KEY", "GOLDQUANT_AI_BASE_URL",
]


def test_providers_from_env_cleared_grok_and_generic_unavailable():
    mod = _providers_mod()
    fn = None
    for name in ("providers_from_env", "get_providers", "build_providers",
                 "load_providers", "available_providers"):
        cand = getattr(mod, name, None)
        if callable(cand):
            fn = cand
            break
    assert fn is not None, "providers module exposes no providers_from_env()"

    saved = {key: os.environ.get(key) for key in AI_ENV_KEYS}
    for key in AI_ENV_KEYS:
        os.environ.pop(key, None)
    try:
        registry = None
        errors = []
        for args in ((), (dict(os.environ),), (os.environ,), (None,)):
            try:
                registry = fn(*args)
                break
            except TypeError as exc:
                errors.append(repr(exc))
        else:
            raise AssertionError(
                f"providers_from_env raised TypeError for every shape: "
                f"{errors}")
        # Reaching here at all proves: no exception with env cleared.
        entries = _registry_entries(registry)
        for wanted, aliases in (
            ("grok", ("grok", "xai", "x-ai")),
            ("generic", ("generic", "openai", "openai_compatible",
                         "openai-compatible", "compatible", "custom")),
        ):
            found = [entries[a] for a in aliases if a in entries]
            for entry in found:
                assert not _provider_available(entry), (
                    f"{wanted} provider reports available with all AI env "
                    f"vars cleared: {entry!r}")
            # Absent from the registry is also a valid "unavailable".
    finally:
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val


# ---------------------------------------------------------------------------
# Analyst construction + analyze() call-shape discovery
# ---------------------------------------------------------------------------

def _find_class(mod, names):
    for name in names:
        cand = getattr(mod, name, None)
        if isinstance(cand, type):
            return cand
    return None


def _make_analyst(provider, rate_limit=None):
    """Construct an Analyst around ``provider`` (defensive call shapes)."""
    mod = _analyst_mod()
    cls = _find_class(mod, ("Analyst", "AiAnalyst", "AIAnalyst",
                            "MarketAnalyst", "RealtimeAnalyst",
                            "LiveAnalyst"))
    assert cls is not None, "analyst module exposes no Analyst class"

    # Documented constructor first (Package 54): Analyst(providers=[p], ...)
    # with max_calls_per_hour as the rate-limit knob. A large rate_limit
    # request (e.g. 3600 = "one call per hour") maps to max_calls_per_hour=1.
    doc_kwargs: dict = {"providers": [provider]}
    if rate_limit is not None and rate_limit >= 60:
        doc_kwargs["max_calls_per_hour"] = 1
    try:
        inst = cls(**doc_kwargs)
        provs = None
        getter = getattr(inst, "_providers", None)
        if callable(getter):
            provs = getter()
        if provs is None or list(provs) == [provider]:
            return inst
    except Exception:  # noqa: BLE001 - fall through to defensive shapes
        pass

    rl_variants: list[dict] = [{}]
    if rate_limit is not None:
        rl_variants = [
            {key: rate_limit}
            for key in ("min_interval_seconds", "rate_limit_seconds",
                        "min_interval", "rate_limit", "cooldown_seconds",
                        "min_seconds_between_calls", "min_call_interval")
        ] + [{}]

    attempts: list = []
    for rl in rl_variants:
        attempts.append(((), {"providers": [provider], **rl}))
        attempts.append(((), {"provider": provider, **rl}))
        attempts.append(((provider,), dict(rl)))
        attempts.append(((), {"providers": {"fake": provider}, **rl}))
        attempts.append(((), {"provider": provider, "cache_ttl": 3600,
                               **rl}))
    attempts.append(((), {"provider": provider}))
    attempts.append(((provider,), {}))
    attempts.append(((), {}))

    errors = []
    for args, kwargs in attempts:
        try:
            return cls(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - try the next shape
            errors.append(repr(exc))
    raise AssertionError(f"could not construct Analyst: {errors}")


class _AnalyzeCaller:
    """Discovers a working analyze() call shape once, then reuses it."""

    def __init__(self, analyst):
        self.analyst = analyst
        self.shape = None

    def _method(self):
        for name in ("analyze", "analyse", "run_analysis", "run"):
            fn = getattr(self.analyst, name, None)
            if callable(fn):
                return fn
        if callable(self.analyst):
            return self.analyst
        raise AssertionError("Analyst exposes no analyze()-style method")

    def call(self, ctx: dict):
        fn = self._method()
        df = ctx["df"]
        shapes = [
            # Documented shape first (Package 54):
            # analyze(symbol, df, indicators_snapshot=..., timeframe=...)
            lambda: fn(ctx["symbol"], df,
                       indicators_snapshot=ctx["indicators"],
                       positions=ctx["positions"],
                       timeframe=ctx["timeframe"]),
            lambda: fn(ctx["symbol"], df),
            lambda: fn(ctx),
            lambda: fn(df),
            lambda: fn(ctx["bars"]),
            lambda: fn(df, ctx),
            lambda: fn(symbol=ctx["symbol"], timeframe=ctx["timeframe"],
                       bars=ctx["bars"]),
            lambda: fn(ctx["symbol"], ctx["timeframe"], df),
        ]
        if self.shape is not None:
            return shapes[self.shape]()
        errors = []
        for idx, shape in enumerate(shapes):
            try:
                out = shape()
            except Exception as exc:  # noqa: BLE001 - try the next shape
                errors.append(repr(exc))
                continue
            if out is not None:
                self.shape = idx
                return out
            errors.append("returned None")
        raise AssertionError(f"analyze() failed for every shape: {errors}")


def _assert_parsed_analysis(result):
    """The canned bullish/long JSON must survive parsing into fields."""
    trend = _field(result, "trend", "direction", "bias", "market_trend")
    assert trend is not None, f"analysis has no trend field: {result!r}"
    assert "bull" in str(trend).lower() or "long" in str(trend).lower() \
        or "up" in str(trend).lower(), f"unexpected trend: {trend!r}"

    confidence = _field(result, "confidence", "confidence_score", "score",
                        "probability")
    assert confidence is not None, \
        f"analysis has no confidence field: {result!r}"
    conf = float(confidence)
    if conf > 1.0:  # percentage form
        conf /= 100.0
    assert abs(conf - 0.82) < 0.05, f"unexpected confidence: {confidence!r}"

    verdict = _field(result, "verdict", "decision", "stance", "call")
    assert verdict is not None, f"analysis has no verdict field: {result!r}"
    assert "long" in str(verdict).lower() or "buy" in str(verdict).lower(), \
        f"unexpected verdict: {verdict!r}"

    suggestion = _field(result, "suggestion", "advice", "recommendation",
                        "action_suggestion", "summary", "reason")
    assert suggestion, f"analysis has no suggestion field: {result!r}"
    assert "long" in str(suggestion).lower() \
        or "pullback" in str(suggestion).lower() \
        or "open_paper" in str(suggestion).lower(), \
        f"unexpected suggestion: {suggestion!r}"


def test_analyst_parses_structured_output():
    fake = _make_fake()
    analyst = _make_analyst(fake, rate_limit=0)
    caller = _AnalyzeCaller(analyst)
    result = caller.call(make_context(BAR_T1))
    assert result is not None, "analyze() returned None"
    assert fake.call_count == 1, \
        f"provider should be called exactly once, got {fake.call_count}"
    _assert_parsed_analysis(result)


def test_analyst_cache_hit_same_bar_time():
    fake = _make_fake()
    analyst = _make_analyst(fake, rate_limit=0)
    caller = _AnalyzeCaller(analyst)
    first = caller.call(make_context(BAR_T1))
    second = caller.call(make_context(BAR_T1))  # same last-bar time
    assert fake.call_count == 1, (
        f"second analyze() with the same bar time must hit the cache; "
        f"provider was called {fake.call_count} times")
    _assert_parsed_analysis(first)
    _assert_parsed_analysis(second)


def test_analyst_rate_limit_respected():
    fake = _make_fake()
    analyst = _make_analyst(fake, rate_limit=3600)  # one call per hour
    caller = _AnalyzeCaller(analyst)
    caller.call(make_context(BAR_T1))
    assert fake.call_count == 1
    try:
        caller.call(make_context(BAR_T2))  # new bar, immediately after
    except Exception as exc:  # noqa: BLE001
        # An explicit rate-limit exception is also "respected".
        assert "rate" in type(exc).__name__.lower() \
            or "limit" in type(exc).__name__.lower() \
            or "rate" in str(exc).lower(), \
            f"unexpected exception from rate-limited analyze(): {exc!r}"
    assert fake.call_count == 1, (
        f"rate limit not respected: provider called {fake.call_count} "
        "times for two back-to-back analyses")


def test_analyst_malformed_output_parse_failed():
    fake = _make_fake(canned="this is definitely not JSON {{{ long bias!!")
    analyst = _make_analyst(fake, rate_limit=0)
    caller = _AnalyzeCaller(analyst)
    result = caller.call(make_context(BAR_T1))  # must not raise
    assert result is not None, \
        "analyze() returned None on malformed provider output"
    flag = _field(result, "parse_failed", "parse_error", "failed_parse")
    status = _field(result, "status", "state", "error", "error_message")
    blob = json.dumps(_as_dict(result), default=str).lower() \
        + " " + str(result).lower()
    marked = flag is True or (
        status is not None and "pars" in str(status).lower()
    ) or "parse_failed" in blob or "parse failed" in blob
    assert marked, (
        f"malformed provider output must mark the analysis parse_failed; "
        f"got: {result!r}")


# ---------------------------------------------------------------------------
# ai_gate: off / advisory never block; confirm enforces the verdict
# ---------------------------------------------------------------------------

def _find_gate():
    analyst_mod = _analyst_mod()
    candidates = []
    for name in ("ai_gate", "gate", "check_gate", "apply_ai_gate",
                 "ai_confirm_gate"):
        fn = getattr(analyst_mod, name, None)
        if callable(fn):
            candidates.append(fn)
    try:
        providers_mod = _providers_mod()
        for name in ("ai_gate", "gate"):
            fn = getattr(providers_mod, name, None)
            if callable(fn):
                candidates.append(fn)
    except AssertionError:
        pass
    for mod_name, rel in (("app.ai.gate", "app/ai/gate.py"),
                          ("ai.gate", "app/ai/gate.py"),
                          ("app.ai.ai_gate", "app/ai/ai_gate.py")):
        try:
            mod = _load_module([mod_name], rel)
        except Exception:  # noqa: BLE001
            continue
        for name in ("ai_gate", "gate", "check"):
            fn = getattr(mod, name, None)
            if callable(fn):
                candidates.append(fn)
    # An Analyst method form is also acceptable.
    return candidates


def _gate_allows(result) -> bool:
    """Normalise a gate result (bool / tuple / dict / object) to allow?"""
    if isinstance(result, bool):
        return result
    if isinstance(result, (tuple, list)) and result:
        return _gate_allows(result[0])
    data = _as_dict(result)
    for key in ("allow", "allowed", "pass", "passed", "ok", "proceed"):
        if key in data:
            return bool(data[key])
    for key in ("blocked", "block", "rejected", "vetoed"):
        if key in data:
            return not bool(data[key])
    for key in ("decision", "verdict", "action", "result"):
        if key in data:
            text = str(data[key]).lower()
            if any(w in text for w in ("block", "reject", "deny", "veto")):
                return False
            if any(w in text for w in ("allow", "pass", "approve", "ok")):
                return True
    if isinstance(result, str):
        text = result.lower()
        if any(w in text for w in ("block", "reject", "deny")):
            return False
        if any(w in text for w in ("allow", "pass", "approve")):
            return True
    raise AssertionError(f"cannot interpret gate result: {result!r}")


def _call_gate(fn, signal, analysis, mode):
    """Try the documented gate call shapes; return the raw gate result."""
    sig_dict = {"direction": signal, "signal": signal,
                "action": "BUY" if signal > 0 else "SELL"}
    shapes = [
        lambda: fn(sig_dict, analysis, mode),
        lambda: fn(sig_dict, analysis, mode=mode),
        lambda: fn(signal, analysis, mode),
        lambda: fn(analysis=analysis, signal=sig_dict, mode=mode),
        lambda: fn(sig_dict, analysis, gate_mode=mode),
        lambda: fn(mode, sig_dict, analysis),
    ]
    errors = []
    for shape in shapes:
        try:
            out = shape()
        except TypeError as exc:
            errors.append(repr(exc))
            continue
        if out is not None:
            return out
        errors.append("returned None")
    raise AssertionError(f"ai_gate failed for every call shape: {errors}")


def _gate(signal, analysis, mode) -> bool:
    candidates = _find_gate()
    assert candidates, "no ai_gate function found in the ai layer"
    errors = []
    for fn in candidates:
        try:
            return _gate_allows(_call_gate(fn, signal, analysis, mode))
        except AssertionError:
            raise
        except Exception as exc:  # noqa: BLE001 - try the next candidate
            errors.append(repr(exc))
    raise AssertionError(f"ai_gate candidates all failed: {errors}")


LONG_SIGNAL = 1
CONTRADICTING = {"trend": "bearish", "confidence": 0.9,
                 "verdict": "short",
                 "suggestion": "Momentum is down; avoid longs."}
AGREEING = {"trend": "bullish", "confidence": 0.9, "verdict": "long",
            "suggestion": "Trend is up; longs are fine."}


def test_ai_gate_off_allows_contradicting_signal():
    assert _gate(LONG_SIGNAL, CONTRADICTING, "off") is True


def test_ai_gate_advisory_allows_contradicting_signal():
    assert _gate(LONG_SIGNAL, CONTRADICTING, "advisory") is True


def test_ai_gate_confirm_blocks_contradicting_signal():
    assert _gate(LONG_SIGNAL, CONTRADICTING, "confirm") is False


def test_ai_gate_confirm_allows_agreeing_signal():
    assert _gate(LONG_SIGNAL, AGREEING, "confirm") is True


# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------

def _run_all() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
        except Exception:  # noqa: BLE001
            failures += 1
            print(f"FAIL {name}")
            traceback.print_exc()
        else:
            print(f"PASS {name}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_run_all())
