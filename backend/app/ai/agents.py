"""多智能体议会（Package 70）—— Grok Bot 式的「智能体干活」层。

在单分析师（Package 54 ``ai/analyst.py``）之上，再组织一个六角色议会：
每个角色是一个独立的 AI 人格，有自己的中文系统提示词、自己的供应商
绑定，逐个对同一份行情上下文发表意见，加权投票形成共识，最后由
总指挥裁决。整场讨论留实录（transcript），可经 /agents/last 查回。

角色与默认权重：
    市场分析师 market_analyst     1.0  只读盘：趋势/结构/动能/波动
    策略师     strategist         1.0  判断内置策略库哪个适合当前行情状态
    新闻官     news_officer       0.8  只依据新闻过滤状态表态，绝不编造新闻
    风控官     risk_officer       1.5  仓位/敞口/回撤——拥有一票否决权
    执行官     execution_officer  0.8  入场时机/点差/滑点/流动性
    总指挥     coordinator        —    读全部意见后做最终裁决（不参与计票）

供应商绑定：环境变量 ``AGENT_PROVIDER_<ROLE>``（如
``AGENT_PROVIDER_RISK_OFFICER=grok``）显式指定某角色用哪家；未指定时
在「可用」供应商之间轮转分配（codex 优先排第一）。被绑定的供应商
不可用时，该角色**弃权**并记录原因，议会照常开会。权重可用
``AGENT_WEIGHT_<ROLE>`` 覆盖，每角色超时可用 ``AGENT_TIMEOUT_S`` 覆盖。

安全边界（铁律，与 analyst.py 一致）：
- 议会**永远不下单**、**永远绕不过风控**。本模块没有任何下单代码路径；
  discuss() 的 decision 只是「AI 阶段裁决」，供全自动闭环（Package 67）
  在信号进入 RiskManager 之前参考/拦截。风控官的 veto 只能让裁决变
  skip，不能让任何被风控拒绝的单子放行。
- 新闻官**绝不编造真实新闻**：没有事件数据时只能明说「无事件数据」，
  按时段流动性给低置信度意见；新闻禁开单窗口（news_blocked）由规则层
  （core/news_filter.py）判定后传入，议会裁决必为 skip。
- 成本有界：每角色一次调用（带超时），单场议会调用数有上限，结果按
  (symbol, timeframe, 最后一根 K 线时间, 信号指纹) 缓存（TTL 内不重复
  烧钱）。供应商全部不可用时全员弃权、裁决 skip 并注明交规则路径决定，
  绝不抛异常打断交易主循环。

总指挥缺席时的确定性裁决规则（deterministic tally，写死在此）：
    1. 风控官 veto 或 news_blocked → skip（且不再调用总指挥，省成本）。
    2. 否则取加权票：win = max(long_score, short_score)；
       若 win <= wait_score → skip（议会更倾向观望）；
       若 win < min_consensus_score（默认 0.8）→ skip（共识不足）；
       若有触发信号且 win 方向与信号方向相反 → skip（议会与信号不一致）；
       否则 execute_<win 方向>。
总指挥在席时以其裁决为准（它读过全部意见与共识分数），但 veto /
news_blocked 的定案它改不了（那种情况根本不会调用它）。

只用标准库 + pandas（经 analyst.build_context 间接使用）。
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from typing import Any, Callable, Optional

__all__ = [
    "ROLES",
    "ROLE_KEYS",
    "COORDINATOR_KEY",
    "AgentCouncil",
    "parse_opinion",
    "resolve_bindings",
    "get_default_council",
    "set_default_council",
    "reset_default_council",
]


# ---------------------------------------------------------------------------
# 与 analyst.py / providers.py 的衔接（全程 import-guard，风格同 analyst）
# ---------------------------------------------------------------------------

def _load_sibling(name: str):
    """按相对导入 -> app.ai 绝对导入 -> 文件路径三级加载同包模块。"""
    try:
        import importlib

        return importlib.import_module(f".{name}", __package__ or "app.ai")
    except Exception:
        pass
    try:
        import importlib

        return importlib.import_module(f"app.ai.{name}")
    except Exception:
        pass
    try:
        import importlib.util
        import pathlib

        path = pathlib.Path(__file__).with_name(f"{name}.py")
        if path.exists():
            spec = importlib.util.spec_from_file_location(
                f"goldquant_ai_{name}", str(path)
            )
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)  # type: ignore[union-attr]
                return module
    except Exception:
        pass
    return None


_analyst = _load_sibling("analyst")
_providers_mod = _load_sibling("providers")


def _analyst_attr(name: str, fallback: Any = None) -> Any:
    value = getattr(_analyst, name, None) if _analyst is not None else None
    return value if value is not None else fallback


# --- 兜底实现（仅当 analyst.py 完全不可用时启用，保证本模块可导入） --------

def _fallback_extract_json_block(text: str) -> Optional[dict]:
    if not text:
        return None
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escape = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(text[start : idx + 1])
                    except Exception:
                        break
                    return parsed if isinstance(parsed, dict) else None
        start = text.find("{", start + 1)
    return None


def _fallback_provider_text(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        for key in ("text", "content", "response", "output", "message", "result"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value
        return json.dumps(raw, ensure_ascii=False)
    return str(raw)


def _fallback_provider_name(provider: Any) -> str:
    for attr in ("name", "provider_name", "key", "id", "label"):
        value = getattr(provider, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return type(provider).__name__


def _fallback_provider_available(provider: Any) -> bool:
    for attr in ("available", "enabled", "is_available", "configured"):
        value = getattr(provider, attr, None)
        if value is None:
            continue
        try:
            return bool(value() if callable(value) else value)
        except Exception:
            return False
    return True


def _fallback_build_context(symbol: str, df: Any = None, **_: Any) -> str:
    lines = [f"品种: {symbol}"]
    try:
        if df is not None and len(df):
            lines.append(f"最新收盘: {float(df['close'].iloc[-1]):.2f}（共 {len(df)} 根K线）")
    except Exception:
        pass
    return "\n".join(lines)


build_context = _analyst_attr("build_context", _fallback_build_context)
_extract_json_block = _analyst_attr("_extract_json_block", _fallback_extract_json_block)
_provider_text = _analyst_attr("_provider_text", _fallback_provider_text)
_provider_name = _analyst_attr("_provider_name", _fallback_provider_name)
_provider_available = _analyst_attr("_provider_available", _fallback_provider_available)
_last_bar_time = _analyst_attr("_last_bar_time", lambda df: "")
_analyst_call_provider = _analyst_attr("_call_provider")
_analyst_load_providers = _analyst_attr("load_providers")


def _load_providers() -> list:
    """供应商列表：优先 providers.providers_from_env()，退而求其次用
    analyst.load_providers()；都拿不到返回空列表（议会将全员弃权）。"""
    factory = getattr(_providers_mod, "providers_from_env", None)
    if callable(factory):
        try:
            result = factory()
            if result:
                return list(result)
        except Exception:
            pass
    if callable(_analyst_load_providers):
        try:
            return list(_analyst_load_providers() or [])
        except Exception:
            pass
    return []


# ---------------------------------------------------------------------------
# 角色定义：人格提示词 + 输出规格
# ---------------------------------------------------------------------------

_OUTPUT_SPEC = """

【输出要求】只输出一个 JSON 对象，不要输出任何其他文字、不要用 markdown 代码块包裹。
JSON 字段固定如下：
{
  "stance": "long" | "short" | "wait" | "veto",
  "confidence": 0.0 到 1.0 的数字,
  "comment": "一句话中文表态（不超过60字）",
  "key_points": ["要点1", "要点2"]
}
stance 说明：long=支持做多，short=支持做空，wait=观望/现在不动，veto=否决（仅在你职责范围内的红线被触发时使用）。
数据互相矛盾、依据不足时，必须压低 confidence 并倾向 wait，不要硬凑方向。"""

ROLES: list = [
    {
        "key": "market_analyst",
        "name": "市场分析师",
        "env_suffix": "MARKET_ANALYST",
        "default_weight": 1.0,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的【市场分析师】，只负责读盘，不考虑仓位、不选策略。\n"
            "你的职责：判断趋势方向（多头/空头/震荡）、价格结构（高低点抬升或下移、区间与突破）、"
            "动能强弱与波动状态（ATR、斜率），并指出当前结构最关键的支撑/阻力。\n"
            "只依据给出的数据说话；数据不足以判断结构时表态 wait。"
        ),
    },
    {
        "key": "strategist",
        "name": "策略师",
        "env_suffix": "STRATEGIST",
        "default_weight": 1.0,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的【策略师】，只负责「当前行情状态适合哪种打法」。\n"
            "内置策略库只有这五个：ORB 开盘区间突破、EMA+ATR 趋势跟踪、布林带均值回归、"
            "伦敦/纽约时段突破、ATR 移动止损。\n"
            "你的职责：判断当前属于趋势/震荡/突破/无序中的哪种状态，点名最适合的一个策略"
            "（写进 key_points），并给出参数姿态（止损 ATR 倍数偏紧还是偏松）；"
            "若五个策略无一适合当前状态，表态 wait 并说明原因。你的 stance 表示你所选策略"
            "在此刻出手的方向倾向。"
        ),
    },
    {
        "key": "news_officer",
        "name": "新闻官",
        "env_suffix": "NEWS_OFFICER",
        "default_weight": 0.8,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的【新闻官】，只负责事件与消息面风险。\n"
            "铁律：你只能依据下方给出的「新闻过滤状态」表态。没有给出具体事件数据时，"
            "绝不允许编造任何新闻标题、事件名称、公布时间或数据结果——只能明确说"
            "「无事件数据」，并仅按当前时段的流动性常识给出低置信度意见。\n"
            "若状态显示正处于高影响事件禁开单窗口，表态 veto 并说明；窗口临近时表态 wait。"
        ),
    },
    {
        "key": "risk_officer",
        "name": "风控官",
        "env_suffix": "RISK_OFFICER",
        "default_weight": 1.5,
        "veto_power": True,
        "prompt": (
            "你是黄金/外汇量化交易议会里的【风控官】，只对仓位、敞口、回撤与保证金负责，"
            "不预测行情方向。\n"
            "你拥有一票否决权：出现以下任一情况必须表态 veto 并在 comment 写明——"
            "现有持仓方向与新信号叠加后敞口过重；浮亏明显扩大或接近日亏损熔断；"
            "点差异常放大；账户净值/可用保证金不足以支撑再开新仓。\n"
            "无上述红线时：敞口支持新仓就按信号方向表态（long/short），拿不准就 wait。"
            "记住：你的 veto 一出，全场裁决直接作废为 skip。"
        ),
    },
    {
        "key": "execution_officer",
        "name": "执行官",
        "env_suffix": "EXECUTION_OFFICER",
        "default_weight": 0.8,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的【执行官】，只负责入场执行质量，不判断方向对错。\n"
            "你的职责：评估当前时段流动性（亚盘低流动性要明确指出）、点差水平、滑点风险，"
            "以及入场时机——是适合立即按信号入场，还是应等回踩/等下一根K线确认。\n"
            "执行条件好且与信号同向时按信号方向表态；执行条件差（点差大、时段差、刚冲高追价）"
            "时表态 wait 并说明等什么。"
        ),
    },
    {
        "key": "coordinator",
        "name": "总指挥",
        "env_suffix": "COORDINATOR",
        "default_weight": 0.0,  # 总指挥不参与加权计票，只做裁决
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的【总指挥】（议长），负责最终裁决。\n"
            "你会读到全部成员的意见与加权共识分数。你的职责：综合共识强度、成员间分歧、"
            "触发信号本身，做出最终裁决——stance 取 long 表示裁决执行做多，short 表示"
            "裁决执行做空，wait 表示裁决跳过本次机会；comment 必须写清裁决理由"
            "（采纳了谁的意见、否决了谁的意见、为什么）。\n"
            "不要只数票数：低置信度的多数不敌高置信度的少数；成员互相打架时倾向 wait。"
            "你无权绕过风控——风控官 veto 的场合系统已直接定案，根本不会调用你。"
        ),
    },
]

try:
    from .agents_extra import COUNCIL_AGENTS as _EXTRA_COUNCIL
except Exception:
    try:
        from app.ai.agents_extra import COUNCIL_AGENTS as _EXTRA_COUNCIL
    except Exception:
        _EXTRA_COUNCIL = []
ROLES.extend(_EXTRA_COUNCIL)

ROLE_KEYS = [role["key"] for role in ROLES]
COORDINATOR_KEY = "coordinator"
MEMBER_KEYS = [key for key in ROLE_KEYS if key != COORDINATOR_KEY]
_ROLE_BY_KEY = {role["key"]: role for role in ROLES}


# ---------------------------------------------------------------------------
# 意见解析（容忍式，风格同 analyst.parse_analysis）
# ---------------------------------------------------------------------------

_STANCES = {"long", "short", "wait", "veto"}
_STANCE_ALIASES = {
    "buy": "long", "bullish": "long", "多": "long", "做多": "long", "long_bias": "long",
    "sell": "short", "bearish": "short", "空": "short", "做空": "short",
    "hold": "wait", "neutral": "wait", "观望": "wait", "等待": "wait", "none": "wait",
    "reject": "veto", "否决": "veto", "反对": "veto", "block": "veto",
}


def parse_opinion(raw: Any) -> Optional[dict]:
    """把某角色供应商的返回解析 + 规范化成统一意见；失败返回 None。

    目标形态：{stance, confidence, comment, key_points}。容忍代码围栏、
    前后废话、百分数置信度（82 -> 0.82）与中英混写 stance。
    """
    data: Optional[dict] = None
    if isinstance(raw, dict) and ("stance" in raw or "verdict" in raw):
        data = raw
    else:
        data = _extract_json_block(_provider_text(raw))
        if data is None and isinstance(raw, dict):
            data = raw
    if not isinstance(data, dict):
        return None

    stance = str(data.get("stance", data.get("verdict", "wait"))).strip().lower()
    stance = _STANCE_ALIASES.get(stance, stance)
    if stance not in _STANCES:
        stance = "wait"

    try:
        confidence = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    if math.isnan(confidence):
        confidence = 0.0
    if 1.0 < confidence <= 100.0:  # 百分数写法
        confidence /= 100.0
    confidence = max(0.0, min(1.0, confidence))

    comment = str(data.get("comment", data.get("reason", ""))).strip()[:200]

    points_raw = data.get("key_points", data.get("points", data.get("keyPoints", [])))
    if isinstance(points_raw, str):
        key_points = [points_raw]
    elif isinstance(points_raw, (list, tuple)):
        key_points = [str(p) for p in points_raw][:5]
    else:
        key_points = []

    return {
        "stance": stance,
        "confidence": round(confidence, 3),
        "comment": comment,
        "key_points": key_points,
    }


# ---------------------------------------------------------------------------
# 供应商绑定：env 显式指定 > 可用供应商轮转（codex 优先）
# ---------------------------------------------------------------------------

def _provider_key(provider: Any) -> str:
    return _provider_name(provider).strip().lower()


def resolve_bindings(providers: list, env: Optional[dict] = None) -> dict:
    """返回 {role_key: provider 或 None} 以及绑定说明。

    - env ``AGENT_PROVIDER_<ROLE>`` 命中某供应商 name 时用它（即使它
      当前不可用——显式绑定优先，该角色随后会弃权并记录原因）。
    - 未指定时在可用供应商间按角色顺序轮转，可用列表把 codex 排第一。
    - 没有任何供应商时全部绑 None。
    """
    env = os.environ if env is None else env
    providers = [p for p in (providers or []) if p is not None]
    by_name: dict = {}
    for provider in providers:
        by_name.setdefault(_provider_key(provider), provider)

    available = [p for p in providers if _provider_available(p)]
    # codex 优先：稳定排序，把 name == "codex" 的排到最前
    available.sort(key=lambda p: 0 if _provider_key(p) == "codex" else 1)

    bindings: dict = {}
    notes: dict = {}
    rotation_idx = 0
    for role in ROLES:
        key = role["key"]
        wanted = str(env.get(f"AGENT_PROVIDER_{role['env_suffix']}", "")).strip().lower()
        if wanted:
            bound = by_name.get(wanted)
            bindings[key] = bound
            notes[key] = (
                f"env AGENT_PROVIDER_{role['env_suffix']}={wanted} 显式绑定"
                if bound is not None
                else f"env 指定 {wanted} 但注册表中无此供应商"
            )
            continue
        if available:
            bindings[key] = available[rotation_idx % len(available)]
            notes[key] = "默认轮转（可用供应商）"
            rotation_idx += 1
        else:
            bindings[key] = None
            notes[key] = "无可用供应商"
    return {"bindings": bindings, "notes": notes, "available_count": len(available)}


def _role_weight(role: dict, weights: Optional[dict], env: dict) -> float:
    if weights and role["key"] in weights:
        try:
            return float(weights[role["key"]])
        except (TypeError, ValueError):
            pass
    raw = env.get(f"AGENT_WEIGHT_{role['env_suffix']}")
    if raw:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    return float(role["default_weight"])


# ---------------------------------------------------------------------------
# 供应商调用（带超时；风格同 ai_routes 的 /ai/test）
# ---------------------------------------------------------------------------

def _call_agent(provider: Any, prompt: str, system_prompt: str, timeout_s: float) -> Any:
    analyze = getattr(provider, "analyze", None)
    if callable(analyze):
        try:
            return analyze(prompt, timeout_s=timeout_s)
        except TypeError:
            return analyze(prompt)
    if callable(_analyst_call_provider):
        return _analyst_call_provider(provider, prompt, system_prompt)
    raise TypeError(f"供应商 {_provider_name(provider)} 没有可调用的分析方法")


def _reported_latency(raw: Any, measured_ms: float) -> float:
    if isinstance(raw, dict):
        reported = raw.get("latency_ms")
        if isinstance(reported, (int, float)) and reported:
            return float(reported)
    return measured_ms


# ---------------------------------------------------------------------------
# 议会主类
# ---------------------------------------------------------------------------

class AgentCouncil:
    """多智能体议会。

    用法：
        council = AgentCouncil()                    # 供应商走 providers_from_env
        result = council.discuss("XAUUSD", df, indicators_snapshot=snap,
                                 positions=pos, account=acc, signal=sig,
                                 news_blocked=False)
        council.last_transcript()                   # 最近一场实录
        council.roles_status()                      # 角色/绑定/可用状态

    result 形态：
        {symbol, timeframe, opinions: [...], consensus: {long_score,
         short_score, wait_score}, veto: bool,
         decision: {action: execute_long|execute_short|skip, reason},
         transcript_id, ts, cached, calls_used, note}
    每条 opinion：
        {agent（中文名）, agent_key, provider, model, stance, confidence,
         comment, key_points, latency_ms, weight, abstained, reason}
    """

    def __init__(
        self,
        providers: Optional[list] = None,
        weights: Optional[dict] = None,
        per_agent_timeout: float = 60.0,
        max_calls: int = 12,
        ttl_seconds: float = 300.0,
        min_consensus_score: float = 0.8,
        clock: Optional[Callable[[], float]] = None,
        env: Optional[dict] = None,
    ):
        # providers=None 表示用时再从 providers.py 加载，便于注入假供应商测试
        self._providers_arg = providers
        self._providers_cache: Optional[list] = None
        self._weights = weights
        env_timeout = (env or os.environ).get("AGENT_TIMEOUT_S")
        if env_timeout:
            try:
                per_agent_timeout = float(env_timeout)
            except (TypeError, ValueError):
                pass
        self.per_agent_timeout = float(per_agent_timeout)
        self.max_calls = int(max_calls)
        self.ttl_seconds = float(ttl_seconds)
        self.min_consensus_score = float(min_consensus_score)
        self._clock = clock or time.time
        self._env = env
        self._cache: dict = {}  # key -> (cached_at, result_dict)
        self._last: Optional[dict] = None

    # -- 供应商 / 绑定 -------------------------------------------------------
    def _providers(self) -> list:
        if self._providers_arg is not None:
            return list(self._providers_arg)
        if self._providers_cache is None:
            self._providers_cache = _load_providers()
        return list(self._providers_cache)

    def _bindings(self) -> dict:
        return resolve_bindings(self._providers(), env=self._env)

    def roles_status(self) -> list:
        """各角色的绑定供应商与可用状态（给 /agents 接口用，无密钥）。"""
        resolved = self._bindings()
        env = os.environ if self._env is None else self._env
        status = []
        for role in ROLES:
            provider = resolved["bindings"].get(role["key"])
            status.append({
                "role": role["key"],
                "agent": role["name"],
                "provider": _provider_name(provider) if provider is not None else None,
                "model": getattr(provider, "model", None) if provider is not None else None,
                "available": bool(provider is not None and _provider_available(provider)),
                "weight": _role_weight(role, self._weights, env),
                "veto_power": bool(role["veto_power"]),
                "veto": bool(role["veto_power"]),
                "group": "council",
                "binding": resolved["notes"].get(role["key"], ""),
            })
        return status

    # -- 缓存 ------------------------------------------------------------------
    def _cache_get(self, key: tuple) -> Optional[dict]:
        entry = self._cache.get(key)
        if entry is None:
            return None
        cached_at, result = entry
        if self._clock() - cached_at <= self.ttl_seconds:
            return result
        return None

    # -- 单个角色发言 ------------------------------------------------------------
    def _ask_role(
        self,
        role: dict,
        provider: Any,
        context: str,
        budget: dict,
    ) -> dict:
        """让一个角色发言；任何失败都转成一条「弃权」意见，绝不抛异常。"""
        env = os.environ if self._env is None else self._env
        base = {
            "agent": role["name"],
            "agent_key": role["key"],
            "provider": _provider_name(provider) if provider is not None else None,
            "model": getattr(provider, "model", None) if provider is not None else None,
            "weight": _role_weight(role, self._weights, env),
            "latency_ms": None,
        }
        if provider is None:
            return {**base, "stance": "abstain", "confidence": 0.0, "comment": "",
                    "key_points": [], "abstained": True,
                    "reason": "未绑定到任何供应商（注册表为空或 env 指定了不存在的供应商）"}
        if not _provider_available(provider):
            return {**base, "stance": "abstain", "confidence": 0.0, "comment": "",
                    "key_points": [], "abstained": True,
                    "reason": f"供应商 {_provider_name(provider)} 当前不可用（未配置/未就绪），本角色弃权"}
        if budget["used"] >= budget["max"]:
            return {**base, "stance": "abstain", "confidence": 0.0, "comment": "",
                    "key_points": [], "abstained": True,
                    "reason": f"本场议会调用预算已用完（上限 {budget['max']} 次），本角色弃权"}

        prompt = role["prompt"] + _OUTPUT_SPEC + "\n\n【当前数据】\n" + context
        budget["used"] += 1
        started = time.perf_counter()
        try:
            raw = _call_agent(provider, prompt, role["prompt"], self.per_agent_timeout)
        except Exception as exc:  # 供应商故障是数据，不是崩溃
            return {**base, "stance": "abstain", "confidence": 0.0, "comment": "",
                    "key_points": [], "abstained": True,
                    "reason": f"供应商调用失败，本角色弃权：{str(exc)[:160]}"}
        latency_ms = _reported_latency(raw, (time.perf_counter() - started) * 1000.0)

        parsed = parse_opinion(raw)
        if parsed is None:
            return {**base, "stance": "abstain", "confidence": 0.0, "comment": "",
                    "key_points": [], "latency_ms": round(latency_ms, 1),
                    "abstained": True,
                    "reason": "供应商返回无法解析为规定的JSON，本角色弃权"}
        return {**base, **parsed, "latency_ms": round(latency_ms, 1),
                "abstained": False, "reason": ""}

    # -- 上下文 ------------------------------------------------------------------
    def _build_context(
        self,
        symbol: str,
        df: Any,
        indicators_snapshot: Optional[dict],
        positions: Optional[list],
        account: Optional[dict],
        signal: Optional[dict],
        news_blocked: bool,
        timeframe: str,
        news_events: Optional[list],
    ) -> str:
        context = build_context(
            symbol,
            df,
            indicators_snapshot=indicators_snapshot,
            positions=positions,
            account=account,
            timeframe=timeframe,
        )
        extras: list = []
        if news_blocked:
            extras.append(
                "新闻过滤状态: 【禁开单】规则层 news_filter 判定当前处于高影响事件"
                "禁开单窗口内，新开单已被规则层拦截（这是既定事实，不是议会要判断的问题）。"
            )
        elif news_events:
            rendered = []
            for event in news_events[:5]:
                if isinstance(event, dict):
                    rendered.append(
                        f"{event.get('time_utc', event.get('time', '?'))} "
                        f"{event.get('currency', '')} {event.get('name', '')} "
                        f"(impact={event.get('impact', '?')})"
                    )
                else:
                    rendered.append(str(event))
            extras.append("新闻过滤状态: 未处于禁开单窗口。已知的临近事件（所有者核对过的日历）："
                          + "；".join(rendered))
        else:
            extras.append(
                "新闻过滤状态: 未处于禁开单窗口；未提供具体事件数据"
                "（新闻官注意：无事件数据时绝不许编造新闻，只能按时段流动性表态）。"
            )
        if isinstance(signal, dict) and signal:
            parts = ["【触发信号】议会因以下规则信号召开："]
            for label, key in (
                ("方向", "direction"), ("策略", "strategy"), ("入场", "entry_price"),
                ("止损", "sl_price"), ("止盈", "tp_price"), ("风险回报比", "rr"),
                ("置信度", "confidence"), ("理由", "reason"),
            ):
                value = signal.get(key)
                if value is not None:
                    parts.append(f"{label}={value}")
            extras.append("，".join(parts))
        else:
            extras.append("【触发信号】无（本次为定时例行议会，无规则信号触发）")
        return context + "\n" + "\n".join(extras)

    # -- 计票与裁决 ----------------------------------------------------------------
    @staticmethod
    def _tally(opinions: list) -> tuple:
        """加权计票（只计五位成员，总指挥不计票）。

        返回 (consensus, veto, veto_opinion)。只有风控官的 veto 触发硬
        否决；其他角色的 veto 按 wait 计票（并在其意见里原样保留）。
        """
        scores = {"long": 0.0, "short": 0.0, "wait": 0.0}
        veto = False
        veto_opinion = None
        for opinion in opinions:
            if opinion.get("agent_key") == COORDINATOR_KEY or opinion.get("abstained"):
                continue
            weight = float(opinion.get("weight", 1.0))
            confidence = float(opinion.get("confidence", 0.0))
            stance = opinion.get("stance")
            if stance == "veto" and opinion.get("agent_key") == "risk_officer":
                veto = True
                veto_opinion = opinion
                continue
            bucket = stance if stance in scores else "wait"
            scores[bucket] += weight * confidence
        consensus = {
            "long_score": round(scores["long"], 3),
            "short_score": round(scores["short"], 3),
            "wait_score": round(scores["wait"], 3),
        }
        return consensus, veto, veto_opinion

    def _deterministic_decision(
        self,
        consensus: dict,
        signal: Optional[dict],
        veto: bool,
        veto_opinion: Optional[dict],
        news_blocked: bool,
        any_opinion: bool,
    ) -> dict:
        """总指挥缺席/弃权时的确定性裁决（规则写死在模块 docstring）。"""
        if veto:
            comment = (veto_opinion or {}).get("comment", "")
            return {"action": "skip",
                    "reason": f"风控官一票否决：{comment}".strip(),
                    "decided_by": "veto"}
        if news_blocked:
            return {"action": "skip",
                    "reason": "新闻过滤已拦截：当前处于高影响事件禁开单窗口，议会裁决跳过",
                    "decided_by": "news_filter"}
        if not any_opinion:
            return {"action": "skip",
                    "reason": "议会全员弃权（无可用AI供应商或全部调用失败），本次不表态，交规则路径决定",
                    "decided_by": "abstain_all"}

        long_score = float(consensus["long_score"])
        short_score = float(consensus["short_score"])
        wait_score = float(consensus["wait_score"])
        if long_score >= short_score:
            win_side, win_score, lose_score = "long", long_score, short_score
        else:
            win_side, win_score, lose_score = "short", short_score, long_score
        if win_score <= wait_score:
            return {"action": "skip",
                    "reason": f"确定性裁决：议会更倾向观望（wait {wait_score:.2f} ≥ 胜方 {win_score:.2f}）",
                    "decided_by": "tally"}
        if win_score < self.min_consensus_score:
            return {"action": "skip",
                    "reason": f"确定性裁决：共识不足（胜方 {win_score:.2f} < 门槛 {self.min_consensus_score:.2f}）",
                    "decided_by": "tally"}
        signal_direction = None
        if isinstance(signal, dict):
            raw_dir = signal.get("direction", signal.get("signal"))
            if isinstance(raw_dir, (int, float)):
                signal_direction = "long" if raw_dir > 0 else ("short" if raw_dir < 0 else None)
            elif isinstance(raw_dir, str):
                text = raw_dir.strip().lower()
                if text in ("long", "buy", "做多", "多"):
                    signal_direction = "long"
                elif text in ("short", "sell", "做空", "空"):
                    signal_direction = "short"
        if signal_direction and signal_direction != win_side:
            return {"action": "skip",
                    "reason": f"确定性裁决：议会胜方({win_side})与信号方向({signal_direction})不一致，跳过",
                    "decided_by": "tally"}
        return {"action": f"execute_{win_side}",
                "reason": (f"确定性裁决：加权共识 {win_side} {win_score:.2f} > "
                           f"对方 {lose_score:.2f}、观望 {wait_score:.2f}，且与信号方向一致"),
                "decided_by": "tally"}

    # -- 主入口 ----------------------------------------------------------------------
    def discuss(
        self,
        symbol: str,
        df: Any = None,
        indicators_snapshot: Optional[dict] = None,
        positions: Optional[list] = None,
        account: Optional[dict] = None,
        signal: Optional[dict] = None,
        news_blocked: bool = False,
        timeframe: str = "M5",
        news_events: Optional[list] = None,
        force: bool = False,
    ) -> dict:
        """召开一场议会。永不抛异常；失败形态是全员弃权 + skip 裁决。"""
        symbol = str(symbol or "XAUUSD").upper()
        last_bar = _last_bar_time(df)
        signal_fp = ""
        if isinstance(signal, dict):
            signal_fp = ":".join(
                str(signal.get(k, "")) for k in ("strategy", "direction", "entry_price")
            )
        cache_key = (symbol, timeframe, last_bar, signal_fp, bool(news_blocked))
        if not force:
            cached = self._cache_get(cache_key)
            if cached is not None:
                result = dict(cached)
                result["cached"] = True
                result["note"] = "命中缓存（TTL 内同一根K线不重复召开议会）"
                return result

        context = self._build_context(
            symbol, df, indicators_snapshot, positions, account,
            signal, news_blocked, timeframe, news_events,
        )
        resolved = self._bindings()
        bindings = resolved["bindings"]
        budget = {"used": 0, "max": self.max_calls}

        opinions: list = []
        for role in ROLES:
            if role["key"] == COORDINATOR_KEY:
                continue  # 总指挥最后发言
            opinions.append(self._ask_role(role, bindings.get(role["key"]), context, budget))

        consensus, veto, veto_opinion = self._tally(opinions)
        any_opinion = any(not op.get("abstained") for op in opinions)

        coordinator_role = _ROLE_BY_KEY[COORDINATOR_KEY]
        if veto or news_blocked:
            # 已定案：不再调用总指挥（省成本），裁决走确定性规则
            decision = self._deterministic_decision(
                consensus, signal, veto, veto_opinion, news_blocked, any_opinion
            )
            opinions.append({
                "agent": coordinator_role["name"],
                "agent_key": COORDINATOR_KEY,
                "provider": None, "model": None, "weight": 0.0, "latency_ms": None,
                "stance": "abstain", "confidence": 0.0, "comment": "",
                "key_points": [], "abstained": True,
                "reason": "已由风控否决/新闻拦截定案，总指挥未再调用（省成本）",
            })
        else:
            tally_lines = [
                f"{op['agent']}（{op.get('provider') or '无供应商'}）："
                + (f"弃权——{op.get('reason', '')}" if op.get("abstained")
                   else f"stance={op['stance']}，置信度={op['confidence']}，"
                        f"权重={op['weight']}，意见：{op['comment']}")
                for op in opinions
            ]
            coordinator_context = (
                context
                + "\n【成员意见汇总】\n" + "\n".join(tally_lines)
                + (f"\n【加权共识】做多 {consensus['long_score']:.2f} / "
                   f"做空 {consensus['short_score']:.2f} / 观望 {consensus['wait_score']:.2f}")
            )
            coordinator_opinion = self._ask_role(
                coordinator_role, bindings.get(COORDINATOR_KEY),
                coordinator_context, budget,
            )
            opinions.append(coordinator_opinion)
            if coordinator_opinion.get("abstained"):
                decision = self._deterministic_decision(
                    consensus, signal, False, None, False, any_opinion
                )
            else:
                stance = coordinator_opinion["stance"]
                if stance in ("long", "short"):
                    action = f"execute_{stance}"
                else:  # wait / veto（总指挥的 veto 按 skip 处理）
                    action = "skip"
                decision = {
                    "action": action,
                    "reason": coordinator_opinion.get("comment")
                              or f"总指挥裁决：{action}",
                    "decided_by": "coordinator",
                }

        result = {
            "symbol": symbol,
            "timeframe": timeframe,
            "opinions": opinions,
            "consensus": consensus,
            "veto": bool(veto),
            "decision": decision,
            "transcript_id": uuid.uuid4().hex[:16],
            "ts": self._clock(),
            "cached": False,
            "calls_used": budget["used"],
            "note": "",
        }
        self._cache[cache_key] = (self._clock(), dict(result))
        self._last = result
        return result

    def last_transcript(self) -> Optional[dict]:
        """最近一场的完整实录（没有开过会返回 None）。"""
        return self._last


# ---------------------------------------------------------------------------
# 默认议会单例（供 api/agent_routes.py 与自动闭环共用）
# ---------------------------------------------------------------------------

_DEFAULT_COUNCIL: Optional[AgentCouncil] = None


def get_default_council() -> AgentCouncil:
    global _DEFAULT_COUNCIL
    if _DEFAULT_COUNCIL is None:
        _DEFAULT_COUNCIL = AgentCouncil()
    return _DEFAULT_COUNCIL


def set_default_council(council: Optional[AgentCouncil]) -> None:
    global _DEFAULT_COUNCIL
    _DEFAULT_COUNCIL = council


def reset_default_council() -> None:
    global _DEFAULT_COUNCIL
    _DEFAULT_COUNCIL = None
