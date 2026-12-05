"""一键演示回测：对全部注册策略批量回测并生成中文报告。

用法（在 backend/ 目录下运行）：

    python3 -m app.demo_backtest --data <行情CSV> --out <输出目录> [--max-rows N]

流程：
  1. 读取并校验 OHLC 行情数据（列：time, open, high, low, close, volume）；
  2. 用注册表（app.strategies.registry.STRATEGIES）中的全部策略逐个跑
     回测引擎（app.backtest.engine.run_backtest），参数与成本口径和实盘
     保持一致（下一根 K 线开盘成交、盘中先止损后止盈、每笔必带硬止损）；
  3. 对其中 2 个带参数网格的策略做小规模网格寻优（参数挖掘）；
  4. 在 --out 目录写出 report.json（结构化结果）与 report.md（中文报告，
     含数据集信息、校验结果、逐策略绩效表与部署建议）。

安全说明：本脚本只做离线回测，不连接 MT5、不下单、不读取任何凭证；
项目默认 PAPER / DRY_RUN，报告中的建议标签（建议模拟部署 / 继续观察 /
不建议使用）仅供研究参考，不构成投资建议。

仅依赖 pandas / numpy / 标准库。若 registry / mining / data_validation
模块暂不可用，本脚本内置等价的兜底实现，保证演示可独立跑通；模块可用
时优先使用正式模块。
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# sys.path bootstrap: 无论以 `python3 -m app.demo_backtest`（在 backend/ 下）
# 还是以脚本路径直接运行，都能找到 app 包。
# ---------------------------------------------------------------------------
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))          # .../backend/app
_BACKEND_DIR = os.path.dirname(_THIS_DIR)                        # .../backend
for _p in (_BACKEND_DIR, _THIS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

REQUIRED_COLUMNS = ["time", "open", "high", "low", "close", "volume"]
GRID_MAX_COMBOS = 27          # 每个策略网格寻优的最大组合数（小规模挖掘）
GRID_TOP_N = 5                # 报告中每个策略保留的寻优 Top 条数
MINING_STRATEGY_COUNT = 2     # 做网格寻优的策略个数


# ===========================================================================
# 数据读取与校验
# ===========================================================================

def load_data(csv_path: str, max_rows: Optional[int] = None) -> Tuple[pd.DataFrame, int]:
    """读取行情 CSV，返回 (DataFrame, 文件总行数)。

    列名统一转小写；time 列解析为 datetime。max_rows>0 时只保留前 N 行。
    """
    df = pd.read_csv(csv_path)
    total_rows = len(df)
    df.columns = [str(c).strip().lower() for c in df.columns]
    if "time" in df.columns:
        df["time"] = pd.to_datetime(df["time"], errors="coerce")
    if max_rows is not None and int(max_rows) > 0:
        df = df.head(int(max_rows))
    return df.reset_index(drop=True), total_rows


def _fallback_validate(df: pd.DataFrame) -> Dict[str, Any]:
    """内置数据校验（data_validation 模块不可用时的兜底实现）。"""
    errors: List[str] = []
    warnings: List[str] = []
    checks: Dict[str, Any] = {}

    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    checks["required_columns"] = not missing
    if missing:
        errors.append(f"缺少必需列: {missing}")
        return {"ok": False, "valid": False, "errors": errors,
                "warnings": warnings, "checks": checks, "rows": int(len(df))}

    checks["rows"] = int(len(df))
    if len(df) == 0:
        errors.append("数据为空")
        return {"ok": False, "valid": False, "errors": errors,
                "warnings": warnings, "checks": checks, "rows": 0}

    t = df["time"]
    checks["time_parseable"] = bool(t.notna().all())
    if not checks["time_parseable"]:
        errors.append(f"time 列有 {int(t.isna().sum())} 行无法解析为时间")
    else:
        checks["time_monotonic"] = bool(t.is_monotonic_increasing)
        if not checks["time_monotonic"]:
            errors.append("time 列不是单调递增（存在乱序或重复时间）")
        dup = int(t.duplicated().sum())
        checks["duplicate_times"] = dup
        if dup:
            warnings.append(f"time 列有 {dup} 个重复时间戳")
        diffs = t.diff().dropna()
        if len(diffs):
            positive = diffs[diffs > pd.Timedelta(0)]
            if len(positive):
                median_gap = positive.median()
                big_gaps = int((diffs > median_gap * 10).sum())
                checks["median_gap_seconds"] = float(median_gap.total_seconds())
                checks["large_gaps"] = big_gaps
                if big_gaps:
                    warnings.append(
                        f"检测到 {big_gaps} 处明显大于中位间隔的时间断档"
                        "（周末/节假日休市断档属正常）")

    for col in ("open", "high", "low", "close"):
        s = pd.to_numeric(df[col], errors="coerce")
        checks[f"{col}_all_positive"] = bool((s > 0).all())
        if s.isna().any():
            errors.append(f"{col} 列有 {int(s.isna().sum())} 个非数值/空值")
        elif (s <= 0).any():
            errors.append(f"{col} 列有 {int((s <= 0).sum())} 个零或负价格")

    if not errors:
        o = pd.to_numeric(df["open"], errors="coerce")
        h = pd.to_numeric(df["high"], errors="coerce")
        lo = pd.to_numeric(df["low"], errors="coerce")
        c = pd.to_numeric(df["close"], errors="coerce")
        bad_hl = int((h < lo).sum())
        checks["high_ge_low"] = bad_hl == 0
        if bad_hl:
            errors.append(f"有 {bad_hl} 行 high < low")
        bad_oc = int(((o < lo) | (o > h) | (c < lo) | (c > h)).sum())
        checks["open_close_in_range"] = bad_oc == 0
        if bad_oc:
            warnings.append(f"有 {bad_oc} 行 open/close 落在 [low, high] 之外")

    ok = not errors
    return {"ok": ok, "valid": ok, "errors": errors,
            "warnings": warnings, "checks": checks, "rows": int(len(df))}


def validate_data(df: pd.DataFrame, csv_path: str) -> Dict[str, Any]:
    """优先调用正式的 app.backtest.data_validation，失败则用内置兜底。"""
    module = None
    for mod_name in ("app.backtest.data_validation", "backtest.data_validation"):
        try:
            module = __import__(mod_name, fromlist=["*"])
            break
        except Exception:
            continue
    if module is not None:
        for fn_name in ("validate_ohlc", "validate_dataframe", "validate_data",
                        "validate_csv", "validate"):
            fn = getattr(module, fn_name, None)
            if not callable(fn):
                continue
            for args in ((df,), (csv_path,), (df, csv_path)):
                try:
                    result = fn(*args)
                except TypeError:
                    continue
                except Exception:
                    break
                if isinstance(result, dict):
                    result.setdefault("source", f"{module.__name__}.{fn_name}")
                    # 统一出一个 ok 字段，兼容 valid/passed 等命名
                    if "ok" not in result:
                        for alt in ("valid", "passed", "is_valid"):
                            if alt in result:
                                result["ok"] = bool(result[alt])
                                break
                        else:
                            result["ok"] = not result.get("errors")
                    return result
    result = _fallback_validate(df)
    result["source"] = "demo_backtest._fallback_validate"
    return result


# ===========================================================================
# 策略注册表
# ===========================================================================

def _fallback_registry() -> Dict[str, dict]:
    """registry 模块不可用时，直接按已知策略类构建等价注册表。"""
    entries: Dict[str, dict] = {}
    specs = [
        ("orb_breakout", "app.strategies.orb_breakout", "ORBBreakoutStrategy", 51001),
        ("ema_atr_trend", "app.strategies.ema_atr_trend", "EmaAtrTrendStrategy", 51002),
        ("bollinger_reversion", "app.strategies.bollinger_reversion",
         "BollingerReversionStrategy", 51003),
        ("session_breakout", "app.strategies.session_breakout",
         "SessionBreakoutStrategy", 51004),
        ("atr_trailing", "app.strategies.atr_trailing", "AtrTrailingWrapper", 51005),
    ]
    for key, mod_name, cls_name, magic in specs:
        try:
            mod = __import__(mod_name, fromlist=[cls_name])
            cls = getattr(mod, cls_name)
        except Exception:
            continue
        entries[key] = {
            "name": getattr(cls, "name", key),
            "cls": cls,
            "magic": magic,
            "default_params": dict(getattr(cls, "default_params", {}) or {}),
            "param_grid": dict(getattr(cls, "param_grid", {}) or {}),
            "description": getattr(cls, "description", "") or "",
        }
    return entries


def load_registry() -> Dict[str, dict]:
    """读取 STRATEGIES 注册表并归一化为统一结构。"""
    raw: Optional[dict] = None
    for mod_name in ("app.strategies.registry", "strategies.registry"):
        try:
            mod = __import__(mod_name, fromlist=["STRATEGIES"])
            raw = getattr(mod, "STRATEGIES", None)
            if isinstance(raw, dict) and raw:
                break
            raw = None
        except Exception:
            continue
    if not raw:
        raw = _fallback_registry()

    registry: Dict[str, dict] = {}
    for idx, (key, entry) in enumerate(raw.items()):  # 保留注册表原始顺序
        if isinstance(entry, dict):
            cls = entry.get("cls") or entry.get("class") or entry.get("strategy_cls")
            name = entry.get("name") or str(key)
            magic = entry.get("magic", entry.get("magic_number", 51001 + idx))
            default_params = entry.get("default_params") or entry.get("params") or {}
            param_grid = entry.get("param_grid") or {}
            description = entry.get("description", "") or ""
        else:  # 注册表值直接是策略类
            cls = entry
            name = getattr(cls, "name", str(key))
            magic = 51001 + idx
            default_params = getattr(cls, "default_params", {}) or {}
            param_grid = getattr(cls, "param_grid", {}) or {}
            description = getattr(cls, "description", "") or ""
        if cls is None:
            continue
        if not default_params:
            default_params = dict(getattr(cls, "default_params", {}) or {})
        if not param_grid:
            param_grid = dict(getattr(cls, "param_grid", {}) or {})
        registry[str(key)] = {
            "name": str(name),
            "cls": cls,
            "magic": int(magic),
            "default_params": dict(default_params),
            "param_grid": dict(param_grid),
            "description": str(description),
        }
    return registry


def make_strategy(entry: dict, params: Optional[dict] = None):
    """按注册表条目实例化策略（签名：magic_number, symbol, params）。"""
    merged = dict(entry["default_params"])
    if params:
        merged.update(params)
    return entry["cls"](magic_number=entry["magic"], symbol="XAUUSD", params=merged)


# ===========================================================================
# 部署建议（推荐标签）
# ===========================================================================

def recommend(metrics: dict) -> Dict[str, Any]:
    """给出建议标签与中文理由。优先用 mining.recommendation，兜底用内置规则。

    标签口径：DEPLOY_PAPER=建议模拟部署 / OBSERVE=继续观察 / REJECT=不建议使用。
    """
    module = None
    for mod_name in ("app.backtest.mining", "backtest.mining"):
        try:
            module = __import__(mod_name, fromlist=["*"])
            break
        except Exception:
            continue
    if module is not None:
        fn = getattr(module, "recommendation", None)
        if callable(fn):
            try:
                out = fn(dict(metrics))
            except TypeError:
                try:
                    out = fn(metrics.get("trades", 0), metrics)
                except Exception:
                    out = None
            except Exception:
                out = None
            if isinstance(out, dict) and out.get("label"):
                reasons = out.get("reasons") or out.get("reason") or []
                if isinstance(reasons, str):
                    reasons = [reasons]
                return {"label": str(out["label"]), "reasons": [str(r) for r in reasons]}
            if isinstance(out, str):
                return {"label": out, "reasons": []}
    return _fallback_recommend(metrics)


def _fallback_recommend(metrics: dict) -> Dict[str, Any]:
    trades = int(metrics.get("trades", 0) or 0)
    ret = float(metrics.get("total_return_pct", 0.0) or 0.0)
    dd = float(metrics.get("max_drawdown_pct", 0.0) or 0.0)
    pf = metrics.get("profit_factor", 0.0)
    pf = float(pf) if pf is not None and math.isfinite(float(pf)) else 0.0
    win = float(metrics.get("win_rate_pct", 0.0) or 0.0)
    reasons: List[str] = []

    if trades == 0:
        return {"label": "REJECT",
                "reasons": ["回测期内没有产生任何交易，无法证明策略有效，不建议使用。"]}
    if trades < 10:
        reasons.append(f"交易次数仅 {trades} 次，样本严重不足，结论不可靠。")
        return {"label": "OBSERVE", "reasons": reasons}
    if ret <= 0:
        reasons.append(f"总收益为 {ret:.2f}%，回测期整体亏损。")
    if pf < 1.0:
        reasons.append(f"盈亏比（PF）为 {pf:.2f}，小于 1，长期期望为负。")
    if dd > 20:
        reasons.append(f"最大回撤 {dd:.2f}% 过大，超过 20% 的风险容忍线。")
    if reasons:
        label = "REJECT" if (ret <= 0 or pf < 1.0) else "OBSERVE"
        return {"label": label, "reasons": reasons}
    if ret > 0 and pf >= 1.2 and dd <= 15 and trades >= 30:
        return {"label": "DEPLOY_PAPER",
                "reasons": [f"收益 {ret:.2f}%、PF {pf:.2f}、最大回撤 {dd:.2f}%、"
                            f"胜率 {win:.1f}%、共 {trades} 笔交易，指标达标，"
                            "可先在模拟盘（PAPER/DRY_RUN）部署验证，禁止直接实盘。"]}
    return {"label": "OBSERVE",
            "reasons": [f"收益 {ret:.2f}%、PF {pf:.2f}、最大回撤 {dd:.2f}%、"
                        f"共 {trades} 笔交易，表现中性，建议延长回测区间或"
                        "完成参数寻优后再评估。"]}


LABEL_CN = {
    "DEPLOY_PAPER": "建议模拟部署",
    "OBSERVE": "继续观察",
    "REJECT": "不建议使用",
}


# ===========================================================================
# 网格参数寻优（小规模）
# ===========================================================================

def _score(metrics: dict) -> float:
    """寻优评分：收益为主、回撤惩罚、无交易重罚（与 mining 的口径一致）。"""
    trades = int(metrics.get("trades", 0) or 0)
    if trades == 0:
        return -1e9
    ret = float(metrics.get("total_return_pct", 0.0) or 0.0)
    dd = float(metrics.get("max_drawdown_pct", 0.0) or 0.0)
    pf = metrics.get("profit_factor", 0.0)
    pf = float(pf) if pf is not None and math.isfinite(float(pf)) else 0.0
    return ret - 0.5 * dd + 2.0 * min(pf, 3.0)


def grid_search(df: pd.DataFrame, entry: dict, run_backtest,
                max_combos: int = GRID_MAX_COMBOS) -> List[Dict[str, Any]]:
    """对单个策略做小规模网格寻优，返回按评分降序的结果列表。"""
    grid = {k: list(v) for k, v in entry["param_grid"].items() if v}
    if not grid:
        return []
    keys = sorted(grid.keys())
    combos = [dict(zip(keys, vals))
              for vals in itertools.product(*(grid[k] for k in keys))]
    if len(combos) > max_combos:  # 等距抽样，保证小规模且覆盖网格
        step = len(combos) / float(max_combos)
        combos = [combos[int(i * step)] for i in range(max_combos)]
    results: List[Dict[str, Any]] = []
    for params in combos:
        try:
            strategy = make_strategy(entry, params)
            out = run_backtest(df, strategy)
            metrics = out["metrics"]
        except Exception as exc:  # 单个组合失败不影响整体寻优
            results.append({"params": params, "score": -1e9,
                            "metrics": None, "error": str(exc)})
            continue
        results.append({"params": params, "score": round(_score(metrics), 4),
                        "metrics": metrics, "error": None})
    results.sort(key=lambda r: r["score"], reverse=True)
    return results


def _official_grid_search(df: pd.DataFrame, key: str,
                          initial_balance: float, lot: float) -> Optional[List[Dict[str, Any]]]:
    """调用正式 mining.grid_search 并归一化结果；不可用/失败时返回 None。"""
    module = None
    for mod_name in ("app.backtest.mining", "backtest.mining"):
        try:
            module = __import__(mod_name, fromlist=["*"])
            break
        except Exception:
            continue
    fn = getattr(module, "grid_search", None) if module is not None else None
    if not callable(fn):
        return None
    try:
        raw = fn(df, key, top_n=GRID_TOP_N, max_combinations=GRID_MAX_COMBOS,
                 initial_balance=initial_balance, lot=lot)
    except Exception:
        return None
    if not isinstance(raw, list):
        return None
    top: List[Dict[str, Any]] = []
    for r in raw:
        if not isinstance(r, dict):
            continue
        top.append({
            "params": r.get("combo") or r.get("params") or {},
            "score": r.get("score"),
            "metrics": r.get("metrics"),
            "recommendation": r.get("recommendation") or r.get("label"),
            "error": None,
        })
    return top


def run_mining(df: pd.DataFrame, registry: Dict[str, dict], run_backtest,
               initial_balance: float = 10000.0, lot: float = 0.01) -> Dict[str, Any]:
    """对前 2 个带参数网格的策略做小规模网格寻优；优先用正式 mining 模块。"""
    candidates = [(k, e) for k, e in registry.items() if e["param_grid"]]
    mining: Dict[str, Any] = {}
    for key, entry in candidates[:MINING_STRATEGY_COUNT]:
        top = _official_grid_search(df, key, initial_balance, lot)
        if top is None:
            top = grid_search(df, entry, run_backtest)[:GRID_TOP_N]
        mining[key] = {
            "strategy": entry["name"],
            "magic": entry["magic"],
            "param_grid": {k: list(v) for k, v in entry["param_grid"].items()},
            "top_results": top,
            "best": top[0] if top else None,
        }
    return mining


# ===========================================================================
# 报告生成
# ===========================================================================

def _json_safe(obj: Any) -> Any:
    """把结果转成可严格 JSON 序列化的数据（inf/nan/时间等做归一化）。"""
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        if math.isnan(f):
            return None
        if math.isinf(f):
            return 999999.0 if f > 0 else -999999.0
        return f
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (pd.Timestamp, datetime)):
        return obj.isoformat()
    return obj


def _fmt(value: Any, digits: int = 2, default: str = "-") -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f) or f >= 999999.0:
        return "∞" if f > 0 else default
    return f"{f:.{digits}f}"


def build_markdown(report: dict) -> str:
    ds = report["dataset"]
    val = report["validation"]
    lines: List[str] = []
    lines.append("# 黄金量化策略演示回测报告（XAUUSD）")
    lines.append("")
    lines.append(f"- 生成时间：{report['generated_at']}")
    lines.append("- 运行模式：离线回测（PAPER / DRY_RUN），不连接 MT5、不下单。")
    lines.append("")
    lines.append("## 数据集")
    lines.append("")
    lines.append(f"- 数据文件：`{ds['path']}`")
    lines.append(f"- 使用行数：{ds['rows']}（文件总行数：{ds['total_rows']}）")
    lines.append(f"- 时间范围：{ds.get('start') or '-'} ～ {ds.get('end') or '-'}")
    lines.append(f"- 标的：{ds.get('symbol', 'XAUUSD')}")
    lines.append("")
    lines.append("## 数据校验")
    lines.append("")
    ok = bool(val.get("ok", not val.get("errors")))
    lines.append(f"- 校验结论：{'✅ 通过' if ok else '❌ 未通过'}"
                 f"（来源：{val.get('source', '内置校验')}）")
    for err in val.get("errors") or []:
        lines.append(f"- 错误：{err}")
    for warn in val.get("warnings") or []:
        lines.append(f"- 警告：{warn}")
    if not val.get("errors") and not val.get("warnings"):
        lines.append("- 无错误、无警告：时间单调递增、OHLC 关系合法、无零/负价格。")
    lines.append("")
    lines.append("## 回测设置")
    lines.append("")
    s = report["settings"]
    lines.append(f"- 初始资金：{s['initial_balance']:.2f} USD；固定手数：{s['lot']} 手"
                 f"（XAUUSD 1.0 手 = 100 盎司）")
    lines.append(f"- 成本：点差 {s['spread_price']}、滑点 {s['slippage_price']}、"
                 f"每笔手续费 {s['cost_per_trade']} USD")
    lines.append("- 执行口径：信号在下一根 K 线开盘成交；盘中先判止损、后判止盈；"
                 "无硬止损的信号一律跳过。")
    lines.append("")
    lines.append("## 策略绩效总览")
    lines.append("")
    lines.append("| 策略 | Magic | 交易次数 | 总收益% | 最大回撤% | 胜率% | PF | 夏普 | 期末权益 | 建议 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for item in report["strategies"]:
        m = item.get("metrics") or {}
        label = LABEL_CN.get(item["recommendation"]["label"], item["recommendation"]["label"])
        if item.get("error"):
            lines.append(f"| {item['name']} | {item['magic']} | - | - | - | - | - | - | - | 运行失败 |")
        else:
            lines.append(
                f"| {item['name']} | {item['magic']} | {int(m.get('trades', 0))} "
                f"| {_fmt(m.get('total_return_pct'))} | {_fmt(m.get('max_drawdown_pct'))} "
                f"| {_fmt(m.get('win_rate_pct'))} | {_fmt(m.get('profit_factor'))} "
                f"| {_fmt(m.get('sharpe'))} | {_fmt(m.get('final_equity'))} | {label} |")
    lines.append("")
    lines.append("## 逐策略建议与理由")
    lines.append("")
    for item in report["strategies"]:
        lines.append(f"### {item['name']}（key: {item['key']}，Magic: {item['magic']}）")
        lines.append("")
        if item.get("description"):
            lines.append(f"- 策略说明：{item['description']}")
        lines.append(f"- 默认参数：`{json.dumps(_json_safe(item['params']), ensure_ascii=False)}`")
        if item.get("error"):
            lines.append(f"- 运行失败：{item['error']}")
        else:
            rec = item["recommendation"]
            label = LABEL_CN.get(rec["label"], rec["label"])
            lines.append(f"- 建议：**{label}**（{rec['label']}）")
            for reason in rec["reasons"]:
                lines.append(f"  - {reason}")
        lines.append("")
    if report.get("mining"):
        lines.append("## 参数寻优（小规模网格）")
        lines.append("")
        for key, block in report["mining"].items():
            lines.append(f"### {block['strategy']}（key: {key}）")
            lines.append("")
            lines.append(f"- 寻优网格：`{json.dumps(_json_safe(block['param_grid']), ensure_ascii=False)}`")
            tops = [r for r in block["top_results"] if r.get("metrics")]
            if not tops:
                lines.append("- 本轮寻优没有得到有效结果。")
            else:
                lines.append("")
                lines.append("| 排名 | 参数 | 评分 | 总收益% | 最大回撤% | PF | 交易次数 |")
                lines.append("| ---: | --- | ---: | ---: | ---: | ---: | ---: |")
                for rank, r in enumerate(tops, start=1):
                    m = r["metrics"]
                    lines.append(
                        f"| {rank} | `{json.dumps(_json_safe(r['params']), ensure_ascii=False)}` "
                        f"| {_fmt(r['score'])} | {_fmt(m.get('total_return_pct'))} "
                        f"| {_fmt(m.get('max_drawdown_pct'))} | {_fmt(m.get('profit_factor'))} "
                        f"| {int(m.get('trades', 0))} |")
            lines.append("")
    lines.append("## 结论")
    lines.append("")
    deploy = [i["name"] for i in report["strategies"]
              if i["recommendation"]["label"] == "DEPLOY_PAPER"]
    if deploy:
        lines.append(f"- 可优先在模拟盘验证的策略：{'、'.join(deploy)}。")
    else:
        lines.append("- 本轮没有策略达到「建议模拟部署」标准，请勿据此上线任何策略。")
    lines.append("- 以上结果仅基于历史数据回测，不代表未来收益；实盘前必须经过"
                 "模拟盘验证，且实盘须显式开启 GOLDQUANT_LIVE=1 并打开应用内总开关。")
    lines.append("- 风控红线：每笔订单必须带硬止损；单笔手数不超过 0.03 手；"
                 "单日亏损达到 3% 熔断停机。")
    lines.append("")
    return "\n".join(lines)


# ===========================================================================
# 主流程
# ===========================================================================

def run_demo(data_path: str, out_dir: str, max_rows: Optional[int] = None,
             initial_balance: float = 10000.0, lot: float = 0.01) -> dict:
    from app.backtest.engine import run_backtest  # bootstrap 后 app 包可导入

    df, total_rows = load_data(data_path, max_rows=max_rows)
    validation = validate_data(df, data_path)

    registry = load_registry()
    strategy_results: List[Dict[str, Any]] = []
    for key, entry in registry.items():
        item: Dict[str, Any] = {
            "key": key,
            "name": entry["name"],
            "magic": entry["magic"],
            "description": entry["description"],
            "params": entry["default_params"],
            "metrics": None,
            "trades_count": 0,
            "error": None,
            "recommendation": {"label": "REJECT", "reasons": []},
        }
        try:
            strategy = make_strategy(entry)
            out = run_backtest(df, strategy, initial_balance=initial_balance, lot=lot)
            item["metrics"] = out["metrics"]
            item["trades_count"] = len(out.get("trades") or [])
            item["recommendation"] = recommend(out["metrics"])
        except Exception as exc:
            item["error"] = str(exc)
            item["recommendation"] = {
                "label": "REJECT",
                "reasons": [f"策略运行失败：{exc}，不建议使用。"],
            }
        strategy_results.append(item)

    mining = run_mining(df, registry, run_backtest,
                        initial_balance=initial_balance, lot=lot) if registry else {}

    start = str(df["time"].iloc[0]) if len(df) and "time" in df.columns else None
    end = str(df["time"].iloc[-1]) if len(df) and "time" in df.columns else None
    report = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "dataset": {
            "path": os.path.abspath(data_path),
            "rows": int(len(df)),
            "total_rows": int(total_rows),
            "start": start,
            "end": end,
            "symbol": "XAUUSD",
        },
        "validation": validation,
        "settings": {
            "initial_balance": float(initial_balance),
            "lot": float(lot),
            "spread_price": 0.30,
            "slippage_price": 0.05,
            "cost_per_trade": 0.36,
            "contract_size": 100.0,
        },
        "strategies": strategy_results,
        "mining": mining,
    }

    os.makedirs(out_dir, exist_ok=True)
    safe = _json_safe(report)
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(safe, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(build_markdown(safe))
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="demo_backtest",
        description="黄金量化一键演示回测：全部注册策略批量回测 + 小规模参数寻优，输出中文报告。")
    parser.add_argument("--data", required=True, help="行情 CSV 路径（列：time,open,high,low,close,volume）")
    parser.add_argument("--out", required=True, help="报告输出目录（写入 report.json 与 report.md）")
    parser.add_argument("--max-rows", type=int, default=None,
                        help="只使用前 N 行数据（冒烟测试用），默认使用全部数据")
    parser.add_argument("--initial-balance", type=float, default=10000.0, help="初始资金（USD）")
    parser.add_argument("--lot", type=float, default=0.01, help="固定回测手数（默认 0.01，硬上限 0.03）")
    args = parser.parse_args(argv)

    if args.lot > 0.03:
        parser.error("--lot 超过硬上限 0.03 手，已拒绝（风控红线）")
    if not os.path.isfile(args.data):
        print(f"错误：数据文件不存在：{args.data}", file=sys.stderr)
        return 1
    try:
        report = run_demo(args.data, args.out, max_rows=args.max_rows,
                          initial_balance=args.initial_balance, lot=args.lot)
    except Exception as exc:
        print(f"演示回测失败：{exc}", file=sys.stderr)
        return 1

    ds = report["dataset"]
    print(f"数据集：{ds['path']}｜行数 {ds['rows']}｜{ds['start']} ～ {ds['end']}")
    print(f"校验：{'通过' if report['validation'].get('ok') else '未通过（详见报告）'}")
    for item in report["strategies"]:
        if item.get("error"):
            print(f"  [{item['key']}] 运行失败：{item['error']}")
        else:
            m = item["metrics"]
            label = LABEL_CN.get(item["recommendation"]["label"], item["recommendation"]["label"])
            print(f"  [{item['key']}] 交易 {m['trades']} 笔｜收益 {m['total_return_pct']:.2f}%｜"
                  f"回撤 {m['max_drawdown_pct']:.2f}%｜PF {m['profit_factor']}｜建议：{label}")
    print(f"报告已写入：{os.path.join(os.path.abspath(args.out), 'report.json')} / report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
