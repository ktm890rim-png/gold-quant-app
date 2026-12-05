"""Parameter mining for gold-quant-app: grid search + Top10 + deployment advice.

What this module does
---------------------
1. **Grid search** over a strategy's ``param_grid`` (from the registry in
   ``backend/app/strategies/registry.py``): every combination of the grid
   values is instantiated, backtested with
   ``backend/app/backtest/engine.py:run_backtest`` and scored.
2. **Drawdown-penalised scoring** (:func:`score_metrics`): higher total
   return / profit factor / Sharpe rank higher; maximum drawdown is
   subtracted explicitly, and results with too few trades are penalised
   so a lucky 2-trade fluke cannot top the table.
3. **Top-10 ranking** (:func:`grid_search` / :func:`mine_all` return the
   best ``top_n`` results, best first).
4. **Deployment recommendation** (:func:`recommendation`): every result
   is labelled

   - ``DEPLOY_PAPER`` — 可部署到模拟盘 (paper / DRY_RUN) 验证
   - ``OBSERVE``      — 继续观察，暂不部署
   - ``REJECT``       — 拒绝，不采用

   with human-readable reasons **in Chinese**, each reason citing the
   actual PF / drawdown / trade-count / Sharpe value against its
   threshold.

Safety
------
Mining only *evaluates* strategies on historical bars. It never places
orders, never enables live trading, and its strongest label is
``DEPLOY_PAPER`` (paper / DRY_RUN) — going live still requires
``GOLDQUANT_LIVE=1`` plus the app master switch, by deliberate human
action. This module never imports anything from ``~/workspace/mt5-trader``.

Only pandas / numpy / stdlib are used.

Result dict shape (one per parameter combination)
-------------------------------------------------
::

    {
        "strategy_key":  str,          # registry key, "" if ad-hoc
        "strategy_name": str,
        "magic":         int,
        "params":        dict,         # full params used (defaults + combo)
        "combo":         dict,         # only the grid-varying keys
        "metrics":       dict,         # engine metrics dict (see engine.py)
        "score":         float,        # drawdown-penalised score
        "recommendation": str,         # DEPLOY_PAPER / OBSERVE / REJECT
        "label":         str,          # alias of "recommendation"
        "reasons":       list[str],    # Chinese reasons
    }

Shared contract recap
---------------------
- Bars DataFrame columns: ``time, open, high, low, close, volume``.
- Registry ``STRATEGIES``: key -> ``{name, cls, magic, default_params,
  param_grid, description}``.
- Engine ``run_backtest(df, strategy, initial_balance=10000.0, lot=0.01,
  spread_price=0.30, slippage_price=0.05, cost_per_trade=0.36,
  contract_size=100.0)`` -> ``{metrics, trades, equity_curve}`` with
  metrics keys ``initial_balance, final_equity, total_return_pct,
  max_drawdown_pct, win_rate_pct, profit_factor, sharpe, trades,
  avg_win, avg_loss``.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

__all__ = [
    "DEPLOY_PAPER",
    "OBSERVE",
    "REJECT",
    "DEPLOY_THRESHOLDS",
    "OBSERVE_THRESHOLDS",
    "expand_param_grid",
    "iter_param_grid",
    "param_grid_combinations",
    "score_metrics",
    "compute_score",
    "score_result",
    "recommendation",
    "recommendation_label",
    "evaluate_recommendation",
    "grid_search",
    "grid_search_strategy",
    "mine_strategy",
    "mine_all",
    "run_mining",
    "run_grid_search",
    "rank_results",
    "results_to_dataframe",
    "to_dataframe",
]

# ---------------------------------------------------------------------------
# Labels & thresholds
# ---------------------------------------------------------------------------

DEPLOY_PAPER = "DEPLOY_PAPER"
OBSERVE = "OBSERVE"
REJECT = "REJECT"

#: Minimum bar a result must clear on *every* dimension for DEPLOY_PAPER.
DEPLOY_THRESHOLDS: Dict[str, float] = {
    "profit_factor": 1.30,
    "max_drawdown_pct": 15.0,   # must be <= this
    "trades": 30,
    "sharpe": 0.80,
    "total_return_pct": 0.0,    # must be > this
}

#: Minimum bar for OBSERVE (anything below this on any dimension -> REJECT,
#: except that a result failing only the DEPLOY bar but clearing OBSERVE
#: on every dimension is OBSERVE).
OBSERVE_THRESHOLDS: Dict[str, float] = {
    "profit_factor": 1.10,
    "max_drawdown_pct": 25.0,   # must be <= this
    "trades": 15,
    "sharpe": 0.0,              # must be >= this
    "total_return_pct": 0.0,    # must be > this
}

#: Score for a result with no trades at all (cannot be evaluated).
NO_TRADES_SCORE = -9999.0

#: Default cap on grid combinations per strategy (keeps mining bounded).
DEFAULT_MAX_COMBINATIONS = 256


# ---------------------------------------------------------------------------
# Lazy imports of registry / engine (both are sibling packages; importing
# lazily keeps this module importable even while they are not present yet,
# and avoids any import-order / circular-import problems).
# ---------------------------------------------------------------------------

def _load_registry() -> Dict[str, Any]:
    """Return the STRATEGIES dict from the strategies registry."""
    try:
        from ..strategies.registry import STRATEGIES  # type: ignore
        return dict(STRATEGIES)
    except Exception:
        pass
    try:
        from app.strategies.registry import STRATEGIES  # type: ignore
        return dict(STRATEGIES)
    except Exception:
        pass
    try:
        from backend.app.strategies.registry import STRATEGIES  # type: ignore
        return dict(STRATEGIES)
    except Exception as exc:  # pragma: no cover - registry missing
        raise ImportError(
            "cannot import STRATEGIES from strategies.registry"
        ) from exc


def _load_run_backtest():
    """Return the engine's run_backtest callable."""
    try:
        from .engine import run_backtest  # type: ignore
        return run_backtest
    except Exception:
        pass
    try:
        from app.backtest.engine import run_backtest  # type: ignore
        return run_backtest
    except Exception:
        pass
    try:
        from backend.app.backtest.engine import run_backtest  # type: ignore
        return run_backtest
    except Exception as exc:  # pragma: no cover - engine missing
        raise ImportError("cannot import run_backtest from backtest.engine") from exc


def _instantiate(cls, magic: int, symbol: str, params: dict):
    """Instantiate a strategy class across the constructor spellings used
    in this project: ``(magic_number, symbol, params)`` keyword-first,
    then positional fallbacks."""
    try:
        return cls(magic_number=int(magic), symbol=symbol, params=dict(params))
    except TypeError:
        pass
    try:
        return cls(int(magic), symbol, dict(params))
    except TypeError:
        pass
    return cls(magic_number=int(magic), params=dict(params))


# ---------------------------------------------------------------------------
# Metrics normalisation
# ---------------------------------------------------------------------------

def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    if not math.isfinite(f):
        return float(default)
    return f


def _extract_metrics(result: Any) -> Dict[str, Any]:
    """Pull a flat metrics dict out of any of the accepted result shapes:

    - engine result: ``{"metrics": {...}, "trades": [...], ...}``
    - a flat metrics dict: ``{"profit_factor": ..., "trades": ...}``
    - a mining result dict (has ``"metrics"``)
    - a pandas Series (one grid-result row)
    - a pandas DataFrame with a single row (or a metrics-as-columns frame)
    """
    if result is None:
        return {}
    if isinstance(result, pd.DataFrame):
        if len(result) == 0:
            return {}
        return _extract_metrics(result.iloc[0])
    if isinstance(result, pd.Series):
        d = result.to_dict()
        # A results_to_dataframe() row carries flattened metric columns.
        return _extract_metrics(d)
    if isinstance(result, dict):
        metrics = result.get("metrics")
        if isinstance(metrics, dict):
            return dict(metrics)
        if isinstance(metrics, pd.Series):
            return dict(metrics.to_dict())
        # Flat dict: keep it if it looks like metrics at all.
        return dict(result)
    # Objects with a .metrics attribute.
    metrics = getattr(result, "metrics", None)
    if isinstance(metrics, dict):
        return dict(metrics)
    return {}


def _normalised_metrics(result: Any) -> Dict[str, float]:
    """Metrics with every scoring field present as a float."""
    m = _extract_metrics(result)
    try:
        pf = float(m.get("profit_factor", 0.0))
    except (TypeError, ValueError, OverflowError):
        pf = 0.0
    # Profit factor may be inf when there are no losing trades.
    pf_value = pf if pf == float("inf") else _as_float(pf, 0.0)
    return {
        "total_return_pct": _as_float(m.get("total_return_pct", 0.0)),
        "max_drawdown_pct": abs(_as_float(m.get("max_drawdown_pct", 0.0))),
        "win_rate_pct": _as_float(m.get("win_rate_pct", 0.0)),
        "profit_factor": pf_value,
        "sharpe": _as_float(m.get("sharpe", 0.0)),
        "trades": int(_as_float(m.get("trades", 0))),
        "final_equity": _as_float(m.get("final_equity", 0.0)),
        "avg_win": _as_float(m.get("avg_win", 0.0)),
        "avg_loss": _as_float(m.get("avg_loss", 0.0)),
    }


def _invalid_metrics(result: Any) -> bool:
    """Do not turn missing/non-finite evidence into deployment advice.

    Positive infinite PF alone is legitimate when every trade won.
    """
    m = _extract_metrics(result)
    for name in ("total_return_pct", "max_drawdown_pct", "profit_factor", "sharpe", "trades"):
        try:
            value = float(m[name])
        except (KeyError, TypeError, ValueError, OverflowError):
            return True
        if name == "profit_factor" and value == float("inf"):
            continue
        if not math.isfinite(value):
            return True
        if name in ("profit_factor", "trades") and value < 0:
            return True
        if name == "trades" and not value.is_integer():
            return True
    return False


def _fmt_pf(pf: float) -> str:
    if isinstance(pf, float) and math.isinf(pf):
        return "∞（无亏损交易）"
    return f"{pf:.2f}"


# ---------------------------------------------------------------------------
# Scoring — drawdown-penalised
# ---------------------------------------------------------------------------

def score_metrics(metrics: Any) -> float:
    """Drawdown-penalised score for one metrics dict (higher is better).

    ::

        score = total_return_pct
                - 0.5 * max_drawdown_pct          # drawdown penalty
                + 8.0 * ln(clamp(profit_factor, 0.01, 5.0))
                + 2.0 * sharpe
                - trade-count penalty

    - The drawdown term is the explicit penalty the ranking is built
      around: gaining 20% with a 30% drawdown scores *worse* than
      gaining 12% with a 5% drawdown.
    - PF enters through a log so PF 1.0 -> 2.0 helps much more than
      PF 3.0 -> 4.0 (diminishing returns, no infinity blow-ups).
    - Trade-count penalty: ``2.0 * max(0, 10 - trades)`` — thin samples
      are discounted; 10+ trades pay no penalty (statistical adequacy
      for *deployment* is judged separately by :func:`recommendation`).
    - No trades at all -> :data:`NO_TRADES_SCORE`.
    """
    if _invalid_metrics(metrics):
        return NO_TRADES_SCORE
    m = _normalised_metrics(metrics)
    trades = m["trades"]
    if trades <= 0:
        return NO_TRADES_SCORE
    pf = m["profit_factor"]
    if math.isinf(pf):
        pf_clamped = 5.0
    else:
        pf_clamped = min(max(pf, 0.01), 5.0)
    score = (
        m["total_return_pct"]
        - 0.5 * m["max_drawdown_pct"]
        + 8.0 * math.log(pf_clamped)
        + 2.0 * m["sharpe"]
        - 2.0 * max(0, 10 - trades)
    )
    return float(score)


#: Aliases (other packages / demos may use either spelling).
compute_score = score_metrics


def score_result(result: Any) -> float:
    """Score any accepted result shape (engine dict / mining dict / row)."""
    return score_metrics(_extract_metrics(result))


# ---------------------------------------------------------------------------
# Recommendation — DEPLOY_PAPER / OBSERVE / REJECT with Chinese reasons
# ---------------------------------------------------------------------------

def recommendation(result: Any) -> Dict[str, Any]:
    """Label one backtest result and explain the label in Chinese.

    Accepts an engine result dict, a flat metrics dict, a mining result
    dict, a pandas Series, or a single-row DataFrame.

    Returns::

        {
            "label":          "DEPLOY_PAPER" | "OBSERVE" | "REJECT",
            "recommendation": <same string as "label">,
            "reasons":        [str, ...],   # Chinese, one per dimension
            "score":          float,
            "metrics":        {normalised metrics used for the decision},
        }

    Thresholds (see DEPLOY_THRESHOLDS / OBSERVE_THRESHOLDS):

    - ``DEPLOY_PAPER``: PF >= 1.30, 最大回撤 <= 15%, 交易数 >= 30,
      夏普 >= 0.80, 总收益 > 0 — 全部达标才可部署到模拟盘。
    - ``OBSERVE``: PF >= 1.10, 最大回撤 <= 25%, 交易数 >= 15,
      夏普 >= 0, 总收益 > 0 — 全部达标但未达到部署线，继续观察。
    - ``REJECT``: 任一观察线未达标（或无交易样本）。
    """
    m = _normalised_metrics(result)
    score = score_metrics(m)
    pf = m["profit_factor"]
    dd = m["max_drawdown_pct"]
    trades = m["trades"]
    sharpe = m["sharpe"]
    ret = m["total_return_pct"]

    reasons: List[str] = []

    if _invalid_metrics(result):
        return {
            "label": REJECT, "recommendation": REJECT,
            "reasons": ["核心回测指标缺失或含无效数值，无法验证表现，拒绝采用。"],
            "score": NO_TRADES_SCORE, "metrics": m,
        }

    if trades <= 0:
        reasons.append("交易次数为 0，无交易样本，无法评估策略有效性，拒绝采用。")
        return {
            "label": REJECT,
            "recommendation": REJECT,
            "reasons": reasons,
            "score": float(score),
            "metrics": m,
        }

    # --- per-dimension reasons (Chinese, value vs. threshold) -------------
    d = DEPLOY_THRESHOLDS
    o = OBSERVE_THRESHOLDS

    if pf >= d["profit_factor"]:
        reasons.append(
            f"盈利因子 PF={_fmt_pf(pf)} ≥ {d['profit_factor']:.2f}，盈利能力达到部署标准。"
        )
    elif pf >= o["profit_factor"]:
        reasons.append(
            f"盈利因子 PF={_fmt_pf(pf)} 介于 {o['profit_factor']:.2f} 与 "
            f"{d['profit_factor']:.2f} 之间，盈利能力尚可但未达到部署标准。"
        )
    else:
        reasons.append(
            f"盈利因子 PF={_fmt_pf(pf)} < {o['profit_factor']:.2f}，盈利能力不足。"
        )

    if dd <= d["max_drawdown_pct"]:
        reasons.append(
            f"最大回撤 {dd:.2f}% ≤ {d['max_drawdown_pct']:.0f}%，回撤控制达到部署标准。"
        )
    elif dd <= o["max_drawdown_pct"]:
        reasons.append(
            f"最大回撤 {dd:.2f}% 介于 {d['max_drawdown_pct']:.0f}% 与 "
            f"{o['max_drawdown_pct']:.0f}% 之间，回撤偏大，未达到部署标准。"
        )
    else:
        reasons.append(
            f"最大回撤 {dd:.2f}% > {o['max_drawdown_pct']:.0f}%，回撤过大，风险不可接受。"
        )

    if trades >= int(d["trades"]):
        reasons.append(
            f"交易次数 {trades} ≥ {int(d['trades'])}，样本量达到部署标准，统计结果较可信。"
        )
    elif trades >= int(o["trades"]):
        reasons.append(
            f"交易次数 {trades} 介于 {int(o['trades'])} 与 {int(d['trades'])} 之间，"
            "样本量尚可但未达到部署标准，需积累更多样本。"
        )
    else:
        reasons.append(
            f"交易次数 {trades} < {int(o['trades'])}，样本量不足，统计结果不可信。"
        )

    if sharpe >= d["sharpe"]:
        reasons.append(
            f"夏普比率 {sharpe:.2f} ≥ {d['sharpe']:.2f}，风险调整后收益达到部署标准。"
        )
    elif sharpe >= o["sharpe"]:
        reasons.append(
            f"夏普比率 {sharpe:.2f} 介于 {o['sharpe']:.2f} 与 {d['sharpe']:.2f} 之间，"
            "风险调整后收益一般，未达到部署标准。"
        )
    else:
        reasons.append(
            f"夏普比率 {sharpe:.2f} < {o['sharpe']:.2f}，风险调整后收益为负或不足。"
        )

    if ret > d["total_return_pct"]:
        reasons.append(f"总收益率 {ret:.2f}% > 0，整体盈利。")
    else:
        reasons.append(f"总收益率 {ret:.2f}% ≤ 0，整体亏损。")

    # --- label decision ----------------------------------------------------
    pf_inf_ok = pf >= d["profit_factor"]
    deploy_ok = (
        pf_inf_ok
        and dd <= d["max_drawdown_pct"]
        and trades >= int(d["trades"])
        and sharpe >= d["sharpe"]
        and ret > d["total_return_pct"]
    )
    observe_ok = (
        pf >= o["profit_factor"]
        and dd <= o["max_drawdown_pct"]
        and trades >= int(o["trades"])
        and sharpe >= o["sharpe"]
        and ret > o["total_return_pct"]
    )

    if deploy_ok:
        label = DEPLOY_PAPER
        reasons.append(
            "综合结论：PF、最大回撤、交易次数与夏普比率全部达到部署标准，"
            "建议部署到模拟盘（DRY_RUN）进行实盘前验证，注意：模拟盘通过不等于可直接实盘。"
        )
    elif observe_ok:
        label = OBSERVE
        reasons.append(
            "综合结论：各项指标达到观察标准但未全部达到部署标准，"
            "建议继续观察并积累样本，暂不部署。"
        )
    else:
        label = REJECT
        reasons.append(
            "综合结论：至少一项核心指标未达到观察标准（PF、最大回撤、"
            "交易次数、夏普比率或总收益），拒绝采用该组参数。"
        )

    return {
        "label": label,
        "recommendation": label,
        "reasons": reasons,
        "score": float(score),
        "metrics": m,
    }


def recommendation_label(result: Any) -> str:
    """Just the label string for a result (DEPLOY_PAPER/OBSERVE/REJECT)."""
    return str(recommendation(result)["label"])


#: Alias.
evaluate_recommendation = recommendation


# ---------------------------------------------------------------------------
# Parameter-grid expansion
# ---------------------------------------------------------------------------

def expand_param_grid(
    param_grid: Optional[Dict[str, Any]],
    max_combinations: Optional[int] = DEFAULT_MAX_COMBINATIONS,
) -> List[Dict[str, Any]]:
    """Expand ``{key: [v1, v2, ...]}`` into a list of combo dicts.

    - Empty / missing grid -> ``[{}]`` (the defaults-only run).
    - Empty candidate lists or a nonpositive cap -> no combinations.
    - A scalar value is treated as a single-element list.
    - Combinations are generated in a deterministic order (keys sorted,
      values in grid order). If the total exceeds ``max_combinations``,
      an evenly spaced deterministic subset of that size is kept, so
      mining stays bounded without losing coverage of the grid edges.
      Pass ``max_combinations=None`` for the full grid.
    """
    if max_combinations is not None and int(max_combinations) <= 0:
        return []
    if not param_grid:
        return [{}]
    keys = sorted(param_grid.keys())
    value_lists: List[List[Any]] = []
    for key in keys:
        values = param_grid[key]
        if isinstance(values, (str, bytes, dict)) or not isinstance(values, Iterable):
            vals = [values]
        else:
            vals = list(values)
        if not vals:
            return []
        value_lists.append(vals)

    # Index directly into the Cartesian product instead of materialising
    # potentially billions of combinations before applying the cap.
    total = math.prod(len(values) for values in value_lists)
    limit = total if max_combinations is None else min(total, int(max_combinations))
    positions = range(total) if limit == total else (
        i * (total - 1) // (limit - 1) if limit > 1 else 0 for i in range(limit)
    )
    combos: List[Dict[str, Any]] = []
    for position in positions:
        chosen = []
        for values in reversed(value_lists):
            position, offset = divmod(position, len(values))
            chosen.append(values[offset])
        combos.append(dict(zip(keys, reversed(chosen))))
    return combos


#: Aliases.
iter_param_grid = expand_param_grid
param_grid_combinations = expand_param_grid


# ---------------------------------------------------------------------------
# Grid search
# ---------------------------------------------------------------------------

def _run_one(
    df: pd.DataFrame,
    cls,
    magic: int,
    symbol: str,
    default_params: Dict[str, Any],
    combo: Dict[str, Any],
    backtest_kwargs: Dict[str, Any],
    run_backtest_fn,
    strategy_key: str,
    strategy_name: str,
) -> Optional[Dict[str, Any]]:
    """Backtest one combo; return a mining result dict (None on failure)."""
    params: Dict[str, Any] = dict(default_params or {})
    params.update(combo)
    try:
        strategy = _instantiate(cls, magic, symbol, params)
        bt = run_backtest_fn(df, strategy, **backtest_kwargs)
    except Exception:
        # A parameter combination that cannot even run (e.g. invalid
        # period ordering inside the strategy) is simply not a candidate;
        # it must not abort the whole mining run.
        return None
    metrics = _extract_metrics(bt)
    if not metrics:
        return None
    rec = recommendation(metrics)
    return {
        "strategy_key": strategy_key,
        "strategy_name": strategy_name,
        "magic": int(magic),
        "params": params,
        "combo": dict(combo),
        "metrics": dict(metrics),
        "score": float(rec["score"]),
        "recommendation": str(rec["label"]),
        "label": str(rec["label"]),
        "reasons": list(rec["reasons"]),
    }


def rank_results(results: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sort mining results by score, best first (stable, deterministic:
    ties break on higher PF, then lower drawdown, then more trades)."""
    def sort_key(r: Dict[str, Any]):
        m = _normalised_metrics(r)
        pf = m["profit_factor"]
        pf_key = 5.0 if math.isinf(pf) else min(pf, 5.0)
        return (
            _invalid_metrics(r),
            -_as_float(r.get("score", score_metrics(m))),
            -pf_key,
            m["max_drawdown_pct"],
            -m["trades"],
        )

    return sorted(results, key=sort_key)


def grid_search(
    df: pd.DataFrame,
    strategy_key: Optional[str] = None,
    *,
    strategy_cls=None,
    magic: Optional[int] = None,
    default_params: Optional[Dict[str, Any]] = None,
    param_grid: Optional[Dict[str, Any]] = None,
    strategy_name: Optional[str] = None,
    symbol: str = "XAUUSD",
    top_n: int = 10,
    max_combinations: Optional[int] = DEFAULT_MAX_COMBINATIONS,
    registry: Optional[Dict[str, Any]] = None,
    **backtest_kwargs: Any,
) -> List[Dict[str, Any]]:
    """Grid-search one strategy over its ``param_grid``; return Top-N.

    Two calling styles:

    - By registry key: ``grid_search(df, "ema_atr_trend")`` — class,
      magic, defaults and grid all come from ``STRATEGIES``.
    - Ad-hoc: pass ``strategy_cls=...``, ``magic=...``,
      ``default_params=...`` and ``param_grid=...`` explicitly.

    ``**backtest_kwargs`` are forwarded verbatim to ``run_backtest``
    (e.g. ``initial_balance``, ``lot``, ``spread_price``).

    Returns at most ``top_n`` result dicts (see module docstring for the
    shape), ranked best-first by the drawdown-penalised score. Failed
    combinations are skipped, never fatal.
    """
    if df is None or len(df) == 0:
        return []

    entry: Dict[str, Any] = {}
    if strategy_key is not None:
        reg = registry if registry is not None else _load_registry()
        if strategy_key not in reg:
            raise KeyError(f"unknown strategy_key: {strategy_key!r}")
        entry = dict(reg[strategy_key] or {})
    cls = strategy_cls if strategy_cls is not None else entry.get("cls")
    if cls is None:
        raise ValueError("grid_search needs a strategy class (registry 'cls' "
                         "or strategy_cls=...)")
    magic_value = int(magic if magic is not None else entry.get("magic", 51001))
    defaults: Dict[str, Any] = dict(
        default_params if default_params is not None
        else (entry.get("default_params") or {})
    )
    # A strategy class may carry its own defaults; registry/defaults win
    # only where explicitly supplied, class defaults fill the gaps.
    class_defaults = getattr(cls, "default_params", None)
    if isinstance(class_defaults, dict):
        merged_defaults = dict(class_defaults)
        merged_defaults.update(defaults)
        defaults = merged_defaults
    grid = param_grid if param_grid is not None else entry.get("param_grid")
    if grid is None:
        grid = getattr(cls, "param_grid", None) or {}
    name = strategy_name or entry.get("name") or getattr(cls, "name", "") \
        or getattr(cls, "__name__", str(cls))
    key = strategy_key or entry.get("key", "") or ""

    run_backtest_fn = _load_run_backtest()
    combos = expand_param_grid(grid, max_combinations=max_combinations)

    results: List[Dict[str, Any]] = []
    for combo in combos:
        result = _run_one(
            df, cls, magic_value, symbol, defaults, combo,
            dict(backtest_kwargs), run_backtest_fn, str(key), str(name),
        )
        if result is not None:
            results.append(result)

    ranked = rank_results(results)
    if top_n is not None:
        ranked = ranked[: max(int(top_n), 0)]
    return ranked


#: Aliases.
grid_search_strategy = grid_search
mine_strategy = grid_search
run_grid_search = grid_search


def mine_all(
    df: pd.DataFrame,
    strategy_keys: Optional[Iterable[str]] = None,
    *,
    top_n: int = 10,
    per_strategy_top_n: Optional[int] = None,
    max_combinations: Optional[int] = DEFAULT_MAX_COMBINATIONS,
    registry: Optional[Dict[str, Any]] = None,
    symbol: str = "XAUUSD",
    **backtest_kwargs: Any,
) -> List[Dict[str, Any]]:
    """Grid-search several (or all) registry strategies; return global Top-N.

    Each strategy is mined with ``per_strategy_top_n`` (default: same as
    ``top_n``) kept per strategy, then all survivors are re-ranked
    together and the global best ``top_n`` are returned.
    """
    if df is None or len(df) == 0:
        return []
    reg = registry if registry is not None else _load_registry()
    keys = list(strategy_keys) if strategy_keys is not None else sorted(reg.keys())
    keep_per = int(per_strategy_top_n) if per_strategy_top_n is not None else int(top_n)

    all_results: List[Dict[str, Any]] = []
    for key in keys:
        try:
            all_results.extend(
                grid_search(
                    df,
                    key,
                    top_n=keep_per,
                    max_combinations=max_combinations,
                    registry=reg,
                    symbol=symbol,
                    **backtest_kwargs,
                )
            )
        except Exception:
            # One broken strategy must not abort mining of the others.
            continue
    ranked = rank_results(all_results)
    if top_n is not None:
        ranked = ranked[: max(int(top_n), 0)]
    return ranked


#: Alias.
run_mining = mine_all


# ---------------------------------------------------------------------------
# Tabular view
# ---------------------------------------------------------------------------

def results_to_dataframe(results: Sequence[Dict[str, Any]]) -> pd.DataFrame:
    """Flatten mining results into a DataFrame (one row per result).

    Columns: strategy_key, strategy_name, magic, score, recommendation,
    the headline metrics, and one column per grid-varying parameter
    (prefixed ``param_``). Useful for reports and for feeding rows back
    into :func:`recommendation` / :func:`score_metrics`.
    """
    rows: List[Dict[str, Any]] = []
    for r in results or []:
        m = _normalised_metrics(r)
        row: Dict[str, Any] = {
            "strategy_key": r.get("strategy_key", ""),
            "strategy_name": r.get("strategy_name", ""),
            "magic": r.get("magic"),
            "score": _as_float(r.get("score", score_metrics(m))),
            "recommendation": r.get("recommendation", r.get("label", "")),
            "total_return_pct": m["total_return_pct"],
            "max_drawdown_pct": m["max_drawdown_pct"],
            "win_rate_pct": m["win_rate_pct"],
            "profit_factor": m["profit_factor"],
            "sharpe": m["sharpe"],
            "trades": m["trades"],
            "final_equity": m["final_equity"],
            "avg_win": m["avg_win"],
            "avg_loss": m["avg_loss"],
        }
        combo = r.get("combo") or {}
        for k in sorted(combo.keys()):
            row[f"param_{k}"] = combo[k]
        row["reasons"] = "；".join(r.get("reasons") or [])
        rows.append(row)
    return pd.DataFrame(rows)


#: Alias.
to_dataframe = results_to_dataframe
