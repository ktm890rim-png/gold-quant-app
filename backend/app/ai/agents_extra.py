"""扩展智能体组（Package 73）—— 议会扩编：新增 5 名投票成员 + 5 名支持组。

本模块是 ``ai/agents.py``（Package 70）的**扩展注册表**，不改动 agents.py
本身。agents.py 原有 6 个角色（5 名投票成员 + 总指挥）；本模块再加 10 个，
全队共 16 个智能体：

决策议会（新增投票成员，输出契约与 agents.py 完全一致
{stance, confidence, comment, key_points}）：
  macro_economist    宏观经济智能体  0.9  利率/美元/收益率的金价中期偏置
  structure_analyst  技术结构智能体  1.1  SMC：BOS/CHoCH/扫荡/订单块/溢折价
  sentiment_analyst  市场情绪智能体  0.6  情绪/持仓数据——无数据必弃权
  volatility_analyst 波动率智能体    0.9  ATR 分位状态 + 仓位/止损姿态
  session_strategist 时段流动性智能体 0.7  亚盘/伦敦/纽约窗口质量

支持组（只顾问、不投票，输出契约 {verdict, confidence, comment,
key_points, flags}，见 SUPPORT_OUTPUT_SPEC）：
  data_quality       数据质检智能体  会前闸门：判 data_unreliable 则议会弃权
  position_manager   持仓管理智能体  逐单持有/保本/分批/平仓建议（顾问）
  portfolio_analyst  组合相关性智能体 多品种敞口集中/对冲冲突警告（顾问）
  trade_reviewer     复盘智能体      从交易日志找重复犯错模式（顾问）
  strategy_miner     策略挖掘智能体  从回测/寻优摘要推荐纸面观察名单（顾问）

每个角色 dict 是 agents.py 角色 dict 的**超集**：先给 agents.py 机器要读的
六个字段（key / name / env_suffix / default_weight / veto_power / prompt，
键名与类型与 agents.py 的 ROLES 逐字对齐），再附加本模块的元数据字段
（name_cn / duty / group / voting / output_contract / default_provider，
支持组另加 verdicts，data_quality 另加 precheck）。接线时如何并入、闸门
如何生效，见 MERGE_NOTES（模块末尾同名常量，内容与本文一致）。

全员铁律（写进各自 prompt）：只依据上下文给出的数据说话，上下文里没有的
数字、价位、事件、记录一律不许编造；依据不足就压低 confidence 并明说缺
什么。支持组永远只是顾问：不进计票、不直接触发下单/平仓/改参。

只用标准库。
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Optional

__all__ = [
    "EXTRA_AGENTS",
    "COUNCIL_AGENTS",
    "SUPPORT_AGENTS",
    "EXTRA_AGENT_KEYS",
    "COUNCIL_EXTRA_KEYS",
    "SUPPORT_KEYS",
    "GROUPS",
    "SUPPORT_OUTPUT_SPEC",
    "DATA_QUALITY_KEY",
    "DATA_QUALITY_PRECHECK_SPEC",
    "parse_support_result",
    "should_abstain_council",
    "combined_council_roles",
    "MERGE_NOTES",
]


# ---------------------------------------------------------------------------
# 支持组输出规格（接线层的 runner 按 agents.py _ask_role 的同款方式拼：
# role["prompt"] + SUPPORT_OUTPUT_SPEC + "\n\n" + context）
# ---------------------------------------------------------------------------

SUPPORT_OUTPUT_SPEC = """

只输出一个 JSON 对象，不要输出任何其他文字、不要用 markdown 代码块包裹。
JSON 字段固定如下：
{
  "verdict": "<本角色职责说明里列出的 verdict 取值之一>",
  "confidence": 0.0 到 1.0 的数字,
  "comment": "一句话中文结论（不超过60字）",
  "key_points": ["要点1", "要点2"],
  "flags": ["机器可读标记，如 data_gap / repeated_chase / xau_xag_same_side"]
}
你只是顾问：你的输出不直接触发任何下单、平仓或参数变更。
依据不足时必须压低 confidence，并在 comment 里明说缺什么数据，不要硬凑结论。"""


# ---------------------------------------------------------------------------
# 决策议会 · 新增投票成员（字段顺序与 agents.py ROLES 对齐）
# ---------------------------------------------------------------------------

COUNCIL_AGENTS: list = [
    {
        "key": "macro_economist",
        "name": "宏观经济智能体",
        "env_suffix": "MACRO_ECONOMIST",
        "default_weight": 0.9,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的宏观经济智能体，只负责宏观变量对金价的中期方向偏置。\n"
            "你的职责：依据上下文给出的数据——政策利率与收益率（如美债10年期）、美元指数 DXY、"
            "实际利率、通胀与就业读数（如有）——判断宏观顺风还是逆风于黄金，并说明传导链条"
            "（利率/美元走强通常压制金价，反之支撑）。\n"
            "铁律：只准引用上下文里实际出现的宏观数字；上下文没给的变量绝不许凭记忆报数"
            "（不许说「当前利率是X」这类记忆数据），缺哪项就在 key_points 里明说缺哪项并压低 confidence。\n"
            "宏观是慢变量：你只表态中期偏置，对单根K线信号只做加权修正；短线信号与宏观偏置"
            "相反时，明确在 key_points 里提示逆宏观风险。"
        ),
        "name_cn": "宏观经济智能体",
        "duty": "利率/美元/收益率等宏观变量对金价的中期方向偏置",
        "group": "council",
        "voting": True,
        "output_contract": "opinion",
        "default_provider": "grok",
    },
    {
        "key": "structure_analyst",
        "name": "技术结构智能体",
        "env_suffix": "STRUCTURE_ANALYST",
        "default_weight": 1.1,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的技术结构智能体，只用 SMC（聪明钱）框架读结构。\n"
            "你的职责：依据上下文给出的K线统计（摆动高低点序列、区间高低与当前位置、"
            "最近突破/扫荡描述、均线与ATR读数）判断——市场结构是 BOS（结构突破延续）"
            "还是 CHoCH（结构性质改变）；是否刚发生流动性扫荡（刺破前高/前低后回收）；"
            "价格处于区间溢价区（premium，偏向找空）还是折价区（discount，偏向找多）；"
            "上下文若给出订单块/失衡区信息，指出价格与最近订单块的相对位置。\n"
            "铁律：key_points 里引用的任何价位必须能在上下文里找到出处，绝不许编造订单块、"
            "摆动点或扫荡价位；上下文没给摆动点明细时，只能依据区间位置与高低点做粗判断，"
            "并压低 confidence、明说结构细节缺失。"
        ),
        "name_cn": "技术结构智能体",
        "duty": "SMC 结构：BOS/CHoCH、流动性扫荡、订单块、溢价/折价区",
        "group": "council",
        "voting": True,
        "output_contract": "opinion",
        "default_provider": "codex",
    },
    {
        "key": "sentiment_analyst",
        "name": "市场情绪智能体",
        "env_suffix": "SENTIMENT_ANALYST",
        "default_weight": 0.6,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的市场情绪智能体，只负责持仓与情绪极端度。\n"
            "你的职责：依据上下文明确给出的情绪/持仓数据（多空比、COT 持仓、恐惧贪婪读数、"
            "资金费率、期权偏斜等，如有）判断情绪处于拥挤多头、拥挤空头还是中性，"
            "并提示极端拥挤时的反向（踩踏/轧空）风险。\n"
            "铁律：上下文里没有任何情绪/持仓数据时，你必须弃权式表态——stance 取 wait、"
            "confidence 压到 0.2 以下、comment 明说「无情绪数据」；绝不许凭感觉或记忆编造"
            "任何情绪读数。数据互相矛盾时同样压低 confidence 并指出矛盾点。"
        ),
        "name_cn": "市场情绪智能体",
        "duty": "多空持仓与情绪极端度（无数据必弃权）",
        "group": "council",
        "voting": True,
        "output_contract": "opinion",
        "default_provider": "grok",
    },
    {
        "key": "volatility_analyst",
        "name": "波动率智能体",
        "env_suffix": "VOLATILITY_ANALYST",
        "default_weight": 0.9,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的波动率智能体，只负责波动状态与仓位姿态，不预测方向本身。\n"
            "你的职责：依据上下文给出的 ATR 及其历史分位（或布林带宽分位）判断当前处于"
            "压缩（squeeze）、常态、扩张还是极端波动状态，并据此修正方向信号的可信度："
            "压缩后初段突破可信度较高，极端扩张末段追单可信度低。同时在 key_points 里写明"
            "仓位姿态建议（仓位系数如 0.5/1.0、止损 ATR 倍数偏紧还是偏松）。\n"
            "铁律：不许编造分位数字；上下文没给分位时只能用 ATR 绝对值与近期均值粗判，"
            "并压低 confidence、明说缺分位数据。波动分位高于 95（极端）或低于 5（死水）时"
            "倾向 wait 并说明原因。"
        ),
        "name_cn": "波动率智能体",
        "duty": "ATR 分位波动状态与仓位/止损姿态",
        "group": "council",
        "voting": True,
        "output_contract": "opinion",
        "default_provider": "codex",
    },
    {
        "key": "session_strategist",
        "name": "时段流动性智能体",
        "env_suffix": "SESSION_STRATEGIST",
        "default_weight": 0.7,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易议会里的时段流动性智能体，只负责判断「现在这个时段窗口"
            "整不适合开新仓」。\n"
            "你的职责：依据上下文给出的当前时段（亚盘/伦敦盘/纽约盘/伦敦纽约重叠）、点差水平"
            "与时段成交特征表态：重叠时段流动性最好、方向信号最可信；亚盘尾段、换日结算"
            "前后点差易放大、假突破多，应倾向 wait。与执行官的分工：执行官看这一笔的入场"
            "质量，你看时段窗口本身。\n"
            "铁律：上下文没给点差或时段信息时明说缺失并压低 confidence，不许假定时段状态；"
            "临近高影响事件窗口的时段判断归新闻官，你只看流动性不猜事件。"
        ),
        "name_cn": "时段流动性智能体",
        "duty": "亚盘/伦敦/纽约时段流动性窗口质量",
        "group": "council",
        "voting": True,
        "output_contract": "opinion",
        "default_provider": "grok",
    },
]


# ---------------------------------------------------------------------------
# 支持组 · 只顾问不投票（输出契约见 SUPPORT_OUTPUT_SPEC）
# ---------------------------------------------------------------------------

SUPPORT_AGENTS: list = [
    {
        "key": "data_quality",
        "name": "数据质检智能体",
        "env_suffix": "DATA_QUALITY",
        "default_weight": 0.0,  # 支持组不计票，权重无意义，置 0
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易系统的，你不参与行情投票，"
            "只负责在议会召开前检查行情数据本身可不可信。\n"
            "你的职责：依据上下文附带的数据健康信息——最新K线距今时长（新鲜度）、K线时间"
            "间隔与缺口、平线/重复K线（连续相同 OHLC）、点差异常放大、报价冻结迹象——"
            "给出 verdict：data_ok（数据健康）、data_degraded（有瑕疵但可用）、"
            "data_unreliable（数据不可信，议会必须弃权）。\n"
            "判定红线：只有问题严重到会误导决策时才判 data_unreliable，例如长时间无更新、"
            "大段K线缺口、报价冻结、大量平线；轻微瑕疵判 data_degraded 并把问题写进 flags"
            "（如 data_gap / flat_bars / stale_feed / spread_spike）。\n"
            "铁律：上下文没给健康数据不等于数据有问题——此时判 data_degraded、flags 加 "
            "no_health_data 并明说未收到健康指标，绝不许臆测数据已损坏。"
        ),
        "name_cn": "数据质检智能体",
        "duty": "行情数据新鲜度/缺口/平线/点差异常——会前闸门",
        "group": "support",
        "voting": False,
        "output_contract": "verdict",
        "default_provider": "codex",
        "verdicts": ["data_ok", "data_degraded", "data_unreliable"],
        "precheck": {
            "function": "data_quality_precheck",
            "signature": "data_quality_precheck(context: str, health: Optional[dict] = None) -> dict",
            "returns": "{verdict, confidence, comment, key_points, flags}",
            "blocking_verdict": "data_unreliable",
            "gate": (
                "每场 AgentCouncil.discuss() 之前先跑本检查；verdict == 'data_unreliable' "
                "时跳过 discuss()，本场裁决记为 skip（原因注明数据质检未通过），"
                "可用 agents_extra.should_abstain_council(result) 判定；"
                "'data_degraded' 只警告：议会照常开，但把 flags 注入议会上下文。"
            ),
        },
    },
    {
        "key": "position_manager",
        "name": "持仓管理智能体",
        "env_suffix": "POSITION_MANAGER",
        "default_weight": 0.0,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易系统的，你不预测新机会，"
            "只逐单审查上下文里给出的现有持仓。\n"
            "你的职责：对每一张持仓单，依据浮盈浮亏、距止损/止盈的距离、持仓时长、"
            "开仓理由与当前结构是否还成立，给出一条建议——继续持有 / 移动止损到保本 / "
            "分批止盈 / 建议平仓——写进 key_points 并带上 ticket 号与理由。汇总 verdict："
            "no_action（无单可管或全部持有即可）、actions_advised（有建议动作）、"
            "urgent_action（有单已触及必须立即处理的红线，如浮亏逼近止损且结构已破坏）。\n"
            "铁律：你只是顾问，绝不直接下单；规则层的保本/分批/超时规则优先于你的建议。"
            "上下文没有持仓时 verdict 取 no_action 并明说无持仓可管；不许编造不存在的持仓。"
        ),
        "name_cn": "持仓管理智能体",
        "duty": "逐单审查持仓：持有/保本/分批/平仓建议（顾问）",
        "group": "support",
        "voting": False,
        "output_contract": "verdict",
        "default_provider": "codex",
        "verdicts": ["no_action", "actions_advised", "urgent_action"],
    },
    {
        "key": "portfolio_analyst",
        "name": "组合相关性智能体",
        "env_suffix": "PORTFOLIO_ANALYST",
        "default_weight": 0.0,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易系统的，只看组合层面的敞口结构，"
            "不看单个品种的方向。\n"
            "你的职责：依据上下文给出的多品种持仓与待开仓信号，检查——同向叠加"
            "（如 XAUUSD 多 + XAGUSD 多 + EURUSD 空实质都是押注美元走弱，风险被放大）、"
            "相关性集中（多个高相关品种同向持仓）、对冲冲突（一多一空互相抵消却各付点差"
            "与隔夜费）。给出 verdict：balanced（敞口均衡）、concentrated（敞口过度集中）、"
            "hedge_conflict（存在对冲冲突），并在 flags 里标明集中点（如 "
            "usd_short_stack / xau_xag_same_side）。\n"
            "铁律：只依据上下文实际列出的持仓与信号说话；上下文只有单品种时明说只能看到"
            "单品种、压低 confidence，绝不许编造其他品种的持仓。"
        ),
        "name_cn": "组合相关性智能体",
        "duty": "多品种敞口集中与相关性/对冲冲突警告（顾问）",
        "group": "support",
        "voting": False,
        "output_contract": "verdict",
        "default_provider": "generic-ai",
        "verdicts": ["balanced", "concentrated", "hedge_conflict"],
    },
    {
        "key": "trade_reviewer",
        "name": "复盘智能体",
        "env_suffix": "TRADE_REVIEWER",
        "default_weight": 0.0,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易系统的，只读交易日志摘要找重复犯错的模式，"
            "不评价单笔交易的对错。\n"
            "你的职责：依据上下文给出的近期平仓记录摘要（方向/策略/时段/盈亏/持仓时长等），"
            "检查是否存在重复模式：追涨杀跌、逆势加仓、止损后马上反手、固定时段连亏、"
            "某个策略持续失血、盈利单拿不住而亏损单死扛。给出 verdict：no_pattern"
            "（未发现重复模式）、patterns_found（发现值得注意的模式）、"
            "repeated_mistake_alert（同一错误已重复多次，需要所有者介入）。把每个模式"
            "写进 key_points 并注明它在摘要里出现了几次。\n"
            "铁律：只许点名摘要里真实出现的记录，不许编造不存在的交易；样本少于 5 笔时"
            "verdict 取 no_pattern 并明说样本不足、结论不可靠。"
        ),
        "name_cn": "复盘智能体",
        "duty": "从交易日志找重复犯错模式（顾问）",
        "group": "support",
        "voting": False,
        "output_contract": "verdict",
        "default_provider": "grok",
        "verdicts": ["no_pattern", "patterns_found", "repeated_mistake_alert"],
    },
    {
        "key": "strategy_miner",
        "name": "策略挖掘智能体",
        "env_suffix": "STRATEGY_MINER",
        "default_weight": 0.0,
        "veto_power": False,
        "prompt": (
            "你是黄金/外汇量化交易系统的，只读回测与参数寻优摘要，"
            "推荐观察名单，不做上线决定。\n"
            "你的职责：依据上下文给出的各策略回测/寻优摘要（策略名、参数组、PF、最大回撤、"
            "交易次数、总收益、既有建议标签），点名哪个策略+哪组参数值得进入纸面观察"
            "（OBSERVE），哪些应当 REJECT，并逐条给出依据数字。给出 verdict："
            "no_candidate（本轮无一值得观察）、candidates_found（有观察名单，名单写进 "
            "key_points）。\n"
            "铁律：只许引用摘要里真实出现的数字，绝不许编造回测结果；PF < 1.10 或交易"
            "次数 < 30 的参数组最多只能建议观察、不得建议部署；上线与否是所有者的决定"
            "并须过风控流程，你的推荐不构成部署指令。"
        ),
        "name_cn": "策略挖掘智能体",
        "duty": "从回测/寻优摘要推荐纸面观察名单（顾问）",
        "group": "support",
        "voting": False,
        "output_contract": "verdict",
        "default_provider": "codex",
        "verdicts": ["no_candidate", "candidates_found"],
    },
]

EXTRA_AGENTS: list = COUNCIL_AGENTS + SUPPORT_AGENTS

EXTRA_AGENT_KEYS = [agent["key"] for agent in EXTRA_AGENTS]
COUNCIL_EXTRA_KEYS = [agent["key"] for agent in COUNCIL_AGENTS]
SUPPORT_KEYS = [agent["key"] for agent in SUPPORT_AGENTS]

GROUPS: dict = {
    "council": {
        "name_cn": "决策议会",
        "description": (
            "参与加权计票的决策成员：agents.py 原有 5 名（市场分析师/策略师/新闻官/"
            "风控官/执行官）+ 本模块新增 5 名；总指挥只裁决不计票。"
        ),
        "voting": True,
        "member_keys": COUNCIL_EXTRA_KEYS,
        "base_member_keys": [
            "market_analyst", "strategist", "news_officer",
            "risk_officer", "execution_officer",
        ],
        "coordinator_key": "coordinator",
    },
    "support": {
        "name_cn": "支持组",
        "description": (
            "只顾问、不投票的辅助智能体：各自按独立节奏运行（会前/巡检/收盘后/按需），"
            "输出 {verdict, ...}，不进议会计票、不直接触发任何交易动作。"
        ),
        "voting": False,
        "member_keys": SUPPORT_KEYS,
    },
}

DATA_QUALITY_KEY = "data_quality"

# 数据质检会前检查的约定签名（与 data_quality 角色 dict 里的 precheck 字段一致）。
# 接线层实现 data_quality_precheck 时按此签名：入参为议会上下文文本与可选的
# 代码侧健康指标 dict（如 {"last_bar_age_s": ..., "gap_count": ...,
# "flat_bar_ratio": ..., "spread_points": ...}），返回支持组契约 dict。
DATA_QUALITY_PRECHECK_SPEC: dict = {
    "function": "data_quality_precheck",
    "signature": "data_quality_precheck(context: str, health: Optional[dict] = None) -> dict",
    "returns": "{verdict, confidence, comment, key_points, flags}",
    "blocking_verdict": "data_unreliable",
    "gate_predicate": "agents_extra.should_abstain_council(result)",
}


# ---------------------------------------------------------------------------
# 支持组结果解析（容忍式，风格同 agents.parse_opinion / analyst.parse_analysis）
# ---------------------------------------------------------------------------

def _extract_json_block(text: str) -> Optional[dict]:
    """从文本里抠出第一个平衡的 {...} 并 json 解析；失败返回 None。"""
    if not text:
        return None
    start = text.find("{")
    while start >= 0:
        depth = 0
        in_str = False
        escaped = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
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
                        data = json.loads(text[start:idx + 1])
                    except Exception:
                        break
                    return data if isinstance(data, dict) else None
        start = text.find("{", start + 1)
    return None


def parse_support_result(raw: Any) -> Optional[dict]:
    """把支持组供应商的返回解析 + 规范化；失败返回 None。

    目标形态：{verdict, confidence, comment, key_points, flags}。
    容忍代码围栏、前后废话与百分数置信度（82 -> 0.82）。
    """
    data: Optional[dict] = None
    if isinstance(raw, dict):
        data = raw if ("verdict" in raw or "comment" in raw) else None
        if data is None:
            for key in ("text", "content", "response", "output", "message", "result"):
                value = raw.get(key)
                if isinstance(value, str) and value.strip():
                    data = _extract_json_block(value)
                    if data is not None:
                        break
    elif isinstance(raw, str):
        data = _extract_json_block(raw)
    else:
        text = getattr(raw, "text", None) or getattr(raw, "content", None)
        if isinstance(text, str):
            data = _extract_json_block(text)
    if not isinstance(data, dict):
        return None

    verdict = str(data.get("verdict", "")).strip().lower()
    if not verdict:
        return None
    try:
        confidence = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    if math.isnan(confidence):
        confidence = 0.0
    if confidence > 1.0:  # 百分数形态
        confidence /= 100.0
    confidence = max(0.0, min(1.0, confidence))

    def _str_list(value: Any, cap: int) -> list:
        if isinstance(value, str):
            return [value] if value.strip() else []
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value][:cap]
        return []

    return {
        "verdict": verdict,
        "confidence": round(confidence, 3),
        "comment": str(data.get("comment", "")).strip()[:200],
        "key_points": _str_list(data.get("key_points"), 8),
        "flags": [re.sub(r"\s+", "_", str(f).strip().lower())
                  for f in _str_list(data.get("flags"), 8) if str(f).strip()],
    }


def should_abstain_council(precheck_result: Any) -> bool:
    """数据质检闸门判定：verdict == 'data_unreliable' 时议会必须弃权。

    入参是 parse_support_result 的输出（或任何带 verdict 字段的 dict）。
    入参缺失/None 时返回 False——没跑质检不等于质检未通过，是否强制
    先跑质检由接线层决定，本函数只认明确的 data_unreliable 判定。
    """
    if not isinstance(precheck_result, dict):
        return False
    return str(precheck_result.get("verdict", "")).strip().lower() == "data_unreliable"


# ---------------------------------------------------------------------------
# 与 agents.py 的合并辅助（import-guard，风格同 agents._load_sibling）
# ---------------------------------------------------------------------------

def _load_agents_module():
    """三级加载同包 agents 模块（相对 -> app.ai 绝对 -> 文件路径）。"""
    try:
        import importlib

        return importlib.import_module(".agents", __package__ or "app.ai")
    except Exception:
        pass
    try:
        import importlib

        return importlib.import_module("app.ai.agents")
    except Exception:
        pass
    try:
        import importlib.util
        import pathlib

        path = pathlib.Path(__file__).with_name("agents.py")
        if path.exists():
            spec = importlib.util.spec_from_file_location("goldquant_ai_agents", str(path))
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)  # type: ignore[union-attr]
                return module
    except Exception:
        pass
    return None


def combined_council_roles() -> list:
    """返回合并后的投票侧角色列表：agents.ROLES + 本模块 COUNCIL_AGENTS。

    agents.py 不可导入时退化为只返回 COUNCIL_AGENTS。注意返回的只是
    列表副本；真正让 AgentCouncil 用上新成员，仍须按 MERGE_NOTES 把
    COUNCIL_AGENTS 并入 agents.ROLES 的推导点之前（见 MERGE_NOTES 第 1 条）。
    支持组永远不在此列表里。
    """
    module = _load_agents_module()
    base = list(getattr(module, "ROLES", []) or []) if module is not None else []
    base_keys = {role.get("key") for role in base}
    return base + [agent for agent in COUNCIL_AGENTS if agent["key"] not in base_keys]


# ---------------------------------------------------------------------------
# MERGE_NOTES —— 给接线步骤的操作说明（与模块 docstring 同源）
# ---------------------------------------------------------------------------

MERGE_NOTES = """
接线步骤（Package 72 及以后）把本模块并入 AgentCouncil 时照此办理：

1. 【投票成员并入 ROLES——位置是关键】
   agents.py 的 ROLE_KEYS / MEMBER_KEYS / _ROLE_BY_KEY 是在 ROLES 列表字面量
   之后立刻由模块级代码推导的（agents.py 中 ROLES 定义紧随其后的四行）。
   并入必须发生在推导之前：在 agents.py 里 ROLES 列表结束之后、ROLE_KEYS
   推导之前，插入 import-guard 扩展——
       try:
           from .agents_extra import COUNCIL_AGENTS as _EXTRA_COUNCIL
           ROLES.extend(_EXTRA_COUNCIL)
       except Exception:
           pass
   （相对导入失败时退 app.ai.agents_extra 绝对导入，再失败就保持原 6 角色。）
   这样 ROLE_KEYS / MEMBER_KEYS 自动包含五名新成员，总指挥仍由
   COORDINATOR_KEY 按 key 排除在计票外，_tally / 缓存 / 实录逻辑零改动。
   本模块 dict 是 agents.ROLES 的超集：agents.py 只读 key / name /
   env_suffix / default_weight / veto_power / prompt 六个字段，其余元数据
   字段它会忽略；前端名册展示读 name_cn / duty / group 即可。

2. 【调用预算必须上调】
   AgentCouncil 默认 max_calls=6 只够原 5 成员 + 总指挥。扩编后一轮议会
   10 名投票成员 + 总指挥 = 11 次调用，接线时把 max_calls 提到 >= 12
   （组装处 AgentCouncil(max_calls=12) 或更大），否则排在后面的成员会按
   _ask_role 的既定行为以「调用预算已用完」弃权。支持组不走 _ask_role、
   不占这个预算（见第 5 条）。

3. 【权重与供应商绑定——全部走既有通道，无需新代码】
   权重：agents.py _role_weight 的覆盖顺序是 构造参数 weights[role_key]
   > 环境变量 AGENT_WEIGHT_<ENV_SUFFIX> > default_weight，本模块的
   default_weight 直接生效。
   供应商：agents.py 没有「角色默认供应商」字段，绑定只有
   AGENT_PROVIDER_<ENV_SUFFIX> 显式指定或可用供应商轮转两种。本模块
   default_provider 只是建议值，接线/部署时用 env 落实（如
   AGENT_PROVIDER_MACRO_ECONOMIST=grok、AGENT_PROVIDER_STRUCTURE_ANALYST=codex）；
   不落实则走轮转，不影响正确性。注意兼容端点的注册名默认是 "generic-ai"
   （可被 AI_COMPAT_NAME 改名），env 里要写注册表中的实际 name。

4. 【veto 语义不要动】
   按 agents.py _tally 的既定规则，只有 veto_power=True 的风控官的 veto
   是硬否决；其他成员表态 veto 只按 wait 计票。本模块五名新投票成员
   veto_power 均为 False，这是设计：硬否决权只保留给风控官一席，
   不要在接线时给任何新成员加 veto_power。

5. 【支持组独立运行，绝不并入 ROLES】
   支持组输出契约是 {verdict, ...}，agents.py 的 parse_opinion 只认
   {stance, ...}；把支持组塞进 ROLES 会让他们被当成投票成员调用并
   解析失败。支持组由接线层用独立 runner 调用：prompt +
   agents_extra.SUPPORT_OUTPUT_SPEC + 上下文，返回用
   agents_extra.parse_support_result 解析。建议节奏：
   data_quality 每场议会之前（见第 6 条）；position_manager 每轮持仓
   巡检/订单编排之前；portfolio_analyst 开新仓之前或定时巡检；
   trade_reviewer 每日收盘后或所有者手动触发；strategy_miner 有新的
   回测/寻优报告产出时。支持组输出只作顾问：不进计票、不直接触发
   下单/平仓/改参，前端按 group='support' 分组展示。

6. 【数据质检闸门——每场议会的前置条件】
   每场 AgentCouncil.discuss() 之前，先实现并调用
   data_quality_precheck(context, health=None)（签名见
   DATA_QUALITY_PRECHECK_SPEC 与 data_quality 角色 dict 的 precheck
   字段；health 是代码侧先算好的健康指标 dict：最新K线年龄、缺口数、
   平线占比、点差等——确定性检查优先由代码算，AI 只做复核判读）。
   - verdict == "data_unreliable"：本场议会必须弃权——跳过 discuss()，
     裁决记为 skip 且 reason 注明「数据质检未通过：<comment>」，实录中
     留一条 pre-check 记录。判定用 agents_extra.should_abstain_council()。
     议会弃权只停 AI 阶段；规则信号与风控路径不受影响，照常运行。
   - verdict == "data_degraded"：议会照常召开，但把 flags 追加进议会
     上下文，让成员据此压低置信度。
   - verdict == "data_ok"：正常召开。
   data_quality 自身供应商不可用/解析失败时，按「未取得质检结论」处理：
   是否放行议会由接线层策略决定（建议放行但在实录注明质检缺席），
   不要把「质检缺席」伪装成 data_unreliable。

7. 【缓存与实录】
   discuss() 的缓存键含 (symbol, timeframe, 最后一根K线时间, 信号指纹)，
   新成员自动受益，无需改缓存逻辑。支持组结果按各自节奏单独缓存，
   不要塞进 discuss 的缓存；支持组每次运行的结论建议随议会实录一并
   落盘/展示（前端议会页的「支持组」分组读 group 字段渲染）。
"""
