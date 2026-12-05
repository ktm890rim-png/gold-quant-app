"""高影响新闻禁开单过滤器（News Blackout Filter）。

用途
----
XAUUSD 与主要外汇对在重大宏观数据公布前后点差急剧放大、行情跳空，
自动交易应在事件窗口内暂停开新单。本模块提供一个纯本地的过滤器：

    事件时间 - pre_minutes  <=  当前时间  <=  事件时间 + post_minutes
    =>  判定为 blocked，AutoTrader / 风控层据此拒绝新开单。

日历从哪来（重要，必读）
------------------------
- 本模块 **不联网、不抓取任何财经日历网站**，代码里也 **没有写死任何
  "真实"事件日期**——写死的日期一旦过期或本身就是错的，会让过滤器在
  错误的时间停摆、或在真正的数据公布时毫无防护，比没有过滤器更危险。
- 事件必须由 **App 所有者本人填写并核对** 后提供，来源建议只用官方
  一手日历：美国劳工统计局 BLS（NFP / CPI 发布日程）、美联储官网
  （FOMC 会议日程）。核对后写入一个 JSON 文件，路径传给 NewsFilter。
- JSON 格式（数组，每条一个事件，时间一律 UTC、ISO 8601）::

      [
        {"name": "Example event", "currency": "USD",
         "impact": "high", "time_utc": "YYYY-MM-DDTHH:MM:SSZ"}
      ]

- 本模块提供的 ``first_friday`` / ``nfp_template`` 等函数只是
  **按规则推算的模板**，不是事实：NFP 通常在每月第一个周五公布、
  但有例外（节假日顺延等），公布时刻还随美国夏令时在 12:30 / 13:30
  UTC 之间切换；CPI 的具体日期每月不同、FOMC 一年约 8 次且无固定
  星期规律，这两类本模块 **不提供自动推算**，只能由所有者按官方
  日程逐条填日期。用模板生成的事件，其 ``name`` 会带
  ``[模板·待核对]`` 标记，核对无误后请改名或直接改用 JSON 填写。

判定规则
--------
- 只对 impact 等级 >= min_impact（默认 "high"）的事件生效；
  未知 impact 字符串按最高等级处理（fail-safe：宁可多停，不可漏停）。
- NewsFilter 可按 currency 过滤（如只关心 USD 事件）。
- 本模块只回答"现在能不能开新单"，不下单、不平仓；已持仓如何处理
  由风控 / 编排层决定。

Stdlib only.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple, Union

__all__ = [
    "Event",
    "NewsFilter",
    "is_blocked",
    "load_events",
    "nth_weekday",
    "first_friday",
    "nfp_template",
    "cpi_template",
    "fomc_template",
]

UTC = timezone.utc

#: impact 等级排序；不在表中的字符串一律按最高等级处理（fail-safe）。
IMPACT_RANK = {"low": 1, "medium": 2, "high": 3}
_UNKNOWN_IMPACT_RANK = 3


def _impact_rank(impact: str) -> int:
    return IMPACT_RANK.get(str(impact).strip().lower(), _UNKNOWN_IMPACT_RANK)


def _as_utc(dt: datetime) -> datetime:
    """把 datetime 归一化为带 UTC 时区的 datetime；naive 按 UTC 解释。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_time(value: Union[str, datetime]) -> datetime:
    """解析 ISO 8601 字符串（支持结尾 'Z'）或 datetime，返回 UTC 时间。"""
    if isinstance(value, datetime):
        return _as_utc(value)
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    return _as_utc(datetime.fromisoformat(text))


def _validated_minutes(value: float, name: str) -> float:
    """Require a finite, nonnegative blackout-window duration."""
    try:
        minutes = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a finite nonnegative number") from None
    if not math.isfinite(minutes) or minutes < 0:
        raise ValueError(f"{name} must be a finite nonnegative number")
    return minutes


@dataclass
class Event:
    """一条宏观事件。``time_utc`` 为公布时刻（UTC），构造时自动归一化。"""

    name: str
    currency: str = "USD"
    impact: str = "high"
    time_utc: Union[datetime, str] = field(default=None)

    def __post_init__(self) -> None:
        if self.time_utc is None:
            raise ValueError("Event.time_utc is required")
        self.time_utc = _parse_time(self.time_utc)
        self.currency = str(self.currency).strip().upper()
        self.impact = str(self.impact).strip().lower()

    def blackout_window(
        self, pre_minutes: float = 30, post_minutes: float = 15
    ) -> Tuple[datetime, datetime]:
        """返回该事件的禁开单窗口 [start, end]（含端点）。"""
        pre_minutes = _validated_minutes(pre_minutes, "pre_minutes")
        post_minutes = _validated_minutes(post_minutes, "post_minutes")
        start = self.time_utc - timedelta(minutes=pre_minutes)
        end = self.time_utc + timedelta(minutes=post_minutes)
        return start, end

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "currency": self.currency,
            "impact": self.impact,
            "time_utc": self.time_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Event":
        return cls(
            name=str(data["name"]),
            currency=str(data.get("currency", "USD")),
            impact=str(data.get("impact", "high")),
            time_utc=data["time_utc"],
        )


def load_events(json_path: Union[str, Path]) -> List[Event]:
    """从所有者填写的 JSON 日历文件加载事件列表（按时间排序）。

    文件不存在或内容为空时返回空列表（过滤器即不拦截），不抛错——
    是否允许在无日历情况下实盘，由上层风控决定。
    """
    path = Path(json_path)
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw is None:
        return []
    if isinstance(raw, dict):  # 容忍 {"events": [...]} 包装
        raw = raw.get("events", [])
    events = [Event.from_dict(item) for item in raw]
    events.sort(key=lambda e: e.time_utc)
    return events


def is_blocked(
    dt_utc: datetime,
    events: Sequence[Event],
    pre_minutes: float = 30,
    post_minutes: float = 15,
    min_impact: str = "high",
) -> Tuple[bool, Optional[Event]]:
    """判断 ``dt_utc`` 是否落在任一事件的禁开单窗口内。

    返回 ``(True, event)`` / ``(False, None)``。同时命中多个事件时，
    返回公布时刻离 ``dt_utc`` 最近的那一个（最相关的那个）。
    """
    pre_minutes = _validated_minutes(pre_minutes, "pre_minutes")
    post_minutes = _validated_minutes(post_minutes, "post_minutes")
    moment = _as_utc(dt_utc)
    threshold = _impact_rank(min_impact)
    best: Optional[Event] = None
    best_gap: Optional[timedelta] = None
    for event in events:
        if _impact_rank(event.impact) < threshold:
            continue
        start, end = event.blackout_window(pre_minutes, post_minutes)
        if start <= moment <= end:
            gap = abs(event.time_utc - moment)
            if best is None or gap < best_gap:
                best, best_gap = event, gap
    return (best is not None), best


# ---------------------------------------------------------------------------
# 周期事件模板（只是按规则推算的模板，不是事实，所有者必须逐条核对官方日程）
# ---------------------------------------------------------------------------


def nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """返回某月第 n 个指定星期几的日期。weekday: 周一=0 … 周日=6，n 从 1 起。"""
    if n < 1:
        raise ValueError("n must be >= 1")
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    day = 1 + offset + (n - 1) * 7
    return date(year, month, day)  # 越界会自然抛 ValueError，属预期


def first_friday(year: int, month: int) -> date:
    """某月第一个周五的日期（NFP 常用规则，仅为模板推算）。"""
    return nth_weekday(year, month, weekday=4, n=1)


def nfp_template(
    year: int,
    month: int,
    hour_utc: int = 13,
    minute_utc: int = 30,
) -> Event:
    """【模板·待核对】按"每月第一个周五"规则推算的 NFP 事件。

    注意：这不是已确认的真实公布安排——NFP 遇节假日会顺延，
    公布时刻随美国夏令时在 12:30 / 13:30 UTC 间切换（默认参数
    13:30 只是冬季常用值）。所有者必须对照 BLS 官方日程逐月核对、
    修正后，才可去掉 name 中的模板标记投入使用。
    """
    day = first_friday(year, month)
    moment = datetime.combine(day, time(hour_utc, minute_utc), tzinfo=UTC)
    return Event(
        name=f"Nonfarm Payrolls [模板·待核对] {year}-{month:02d}",
        currency="USD",
        impact="high",
        time_utc=moment,
    )


def cpi_template(
    year: int, month: int, day: int, hour_utc: int = 13, minute_utc: int = 30
) -> Event:
    """【模板·待核对】CPI 事件：日期每月不同、无固定星期规律，
    ``day`` 必须由所有者按 BLS 官方日程填写，本函数不做任何推算。"""
    moment = datetime(year, month, day, hour_utc, minute_utc, tzinfo=UTC)
    return Event(
        name=f"CPI [模板·待核对] {year}-{month:02d}",
        currency="USD",
        impact="high",
        time_utc=moment,
    )


def fomc_template(
    meeting_date: date, hour_utc: int = 18, minute_utc: int = 0
) -> Event:
    """【模板·待核对】FOMC 利率决议事件：会议日期一年约 8 次、无固定
    星期规律，``meeting_date`` 必须由所有者按美联储官网日程填写，
    本函数不做任何推算；公布时刻同样随夏令时变化，须一并核对。"""
    moment = datetime.combine(meeting_date, time(hour_utc, minute_utc), tzinfo=UTC)
    return Event(
        name=f"FOMC Rate Decision [模板·待核对] {meeting_date.isoformat()}",
        currency="USD",
        impact="high",
        time_utc=moment,
    )


# ---------------------------------------------------------------------------
# 过滤器
# ---------------------------------------------------------------------------


class NewsFilter:
    """新闻禁开单过滤器。

    事件来源二选一（或叠加）：构造时直接传 ``events``，或传
    ``json_path`` 指向所有者填写核对过的 JSON 日历文件；
    两者都不给时事件列表为空，过滤器不拦截任何时间点。

    参数：
    - ``pre_minutes`` / ``post_minutes``：事件前后禁开单分钟数。
    - ``currencies``：只关心这些货币的事件（如 ``{"USD"}``），None 表示全部。
    - ``min_impact``：最低拦截等级，默认 ``"high"``。
    """

    def __init__(
        self,
        events: Optional[Iterable[Event]] = None,
        json_path: Optional[Union[str, Path]] = None,
        pre_minutes: float = 30,
        post_minutes: float = 15,
        currencies: Optional[Iterable[str]] = None,
        min_impact: str = "high",
    ) -> None:
        loaded: List[Event] = load_events(json_path) if json_path else []
        if events:
            loaded.extend(events)
        loaded.sort(key=lambda e: e.time_utc)
        self._events = loaded
        self.pre_minutes = _validated_minutes(pre_minutes, "pre_minutes")
        self.post_minutes = _validated_minutes(post_minutes, "post_minutes")
        self.currencies = (
            {str(c).strip().upper() for c in currencies} if currencies else None
        )
        self.min_impact = str(min_impact).strip().lower()

    # -- 事件管理 -----------------------------------------------------------

    @property
    def events(self) -> List[Event]:
        """当前生效的全部事件（已按时间排序的副本）。"""
        return list(self._events)

    def add_event(self, event: Event) -> None:
        self._events.append(event)
        self._events.sort(key=lambda e: e.time_utc)

    def reload(self, json_path: Union[str, Path]) -> int:
        """从 JSON 文件重新加载（替换现有事件），返回加载条数。"""
        self._events = load_events(json_path)
        return len(self._events)

    def _relevant_events(self) -> List[Event]:
        if self.currencies is None:
            return self._events
        return [e for e in self._events if e.currency in self.currencies]

    # -- 判定 ---------------------------------------------------------------

    def check(
        self, dt_utc: Optional[datetime] = None
    ) -> Tuple[bool, Optional[Event]]:
        """判断某时刻（默认当前 UTC 时间）是否禁开单。

        返回 ``(blocked, event)``：blocked 为 True 时 event 是命中的事件，
        调用方（AutoTrader / 风控）应拒绝新开单并可把 event 记入审计日志。
        """
        moment = _as_utc(dt_utc) if dt_utc is not None else datetime.now(UTC)
        return is_blocked(
            moment,
            self._relevant_events(),
            pre_minutes=self.pre_minutes,
            post_minutes=self.post_minutes,
            min_impact=self.min_impact,
        )

    def next_event(
        self, dt_utc: Optional[datetime] = None
    ) -> Optional[Event]:
        """返回下一个相关事件：其禁开单窗口尚未结束的、时间最早的一个
        （可能就是当前正在命中的事件）；没有则返回 None。"""
        moment = _as_utc(dt_utc) if dt_utc is not None else datetime.now(UTC)
        threshold = _impact_rank(self.min_impact)
        for event in self._relevant_events():
            if _impact_rank(event.impact) < threshold:
                continue
            _, end = event.blackout_window(self.pre_minutes, self.post_minutes)
            if end >= moment:
                return event
        return None
