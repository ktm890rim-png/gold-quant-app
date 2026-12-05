"""用户策略模板（复制我，改名后填规则）。

用法
----
1. 把本文件复制一份到同目录，改成策略的英文小写名，例如
   ``my_gold_strategy.py``（文件名就是注册 key，不要以下划线开头，
   下划线开头的文件不会被注册）。
2. 在下面标了 [填这里] 的地方，把用户给的原始规则（Pine 代码 / 文字
   规则 / 截图 / .mq5）逐条翻译成 Python，原文是什么样就按什么样写，
   不许自行发明原文里没定义的变量、指标或参数——原文里看不懂/没定义
   的标识符，原样报回给用户确认，不要猜。
3. 类名保持以 ``Strategy`` 结尾；一个文件只放一个策略类（有多个类时
   在模块里写一行 ``STRATEGY_CLASS = 你的类名`` 指明用哪个）。
4. 保存后 ``user_registry`` 会自动：校验 -> 分配 Magic（从 52001 起）
   -> 注册进 USER_STRATEGIES，之后就能回测、能在图表上看信号、能被
   自动交易引擎调用。校验不过的模块会被跳过，原因记在
   ``user_registry.LOAD_ERRORS`` 里，不会拖垮 App。

铁律
----
- 每笔信号必须带硬止损 sl_price（没有止损的信号会被基类的
  finalize_signals 直接清零，加载校验也会拦下）。
- signal 只能是 1（做多）/ -1（做空）/ 0（无信号）。
- 原始文件永远不动：用户给的原文存档在项目根目录
  ``user-strategies/originals/``，本文件只是它的 Python 翻译版。
"""
from __future__ import annotations

from typing import Any, Dict

import numpy as np
import pandas as pd

try:  # 正常包内导入（user_lib 是 strategies 的子包，..base 即策略基类）
    from ..base import BaseStrategy, atr as _atr, ema as _ema
except ImportError:  # 被按文件直接加载时的退路
    try:
        from base import BaseStrategy, atr as _atr, ema as _ema  # type: ignore
    except ImportError:
        from backend.app.strategies.base import (  # type: ignore
            BaseStrategy, atr as _atr, ema as _ema,
        )

__all__ = ["MyStrategy", "DEFAULT_PARAMS", "PARAM_GRID"]


# ---------------------------------------------------------------------------
# [填这里 1/5] 参数：把原文里的参数（周期、倍数、开关……）逐个列在这里，
# 默认值必须用原文给的数值；原文没给的，写 None 并在注释里注明“原文未给”。
# ---------------------------------------------------------------------------
DEFAULT_PARAMS: Dict[str, Any] = {
    "ema_fast": 20,          # 示例：快线周期（原文：EMA 20）
    "ema_slow": 50,          # 示例：慢线周期（原文：EMA 50）
    "atr_period": 14,        # 示例：ATR 周期
    "sl_atr_mult": 1.5,      # 示例：止损 = 入场价 -/+ 1.5 * ATR（硬止损）
    "tp_atr_mult": 3.0,      # 示例：止盈 = 入场价 +/- 3.0 * ATR
}

# 参数寻优网格（回测实验室参数挖掘用；没有需要寻优的参数就留空 dict）。
PARAM_GRID: Dict[str, Any] = {
    "ema_fast": [10, 20, 30],
    "ema_slow": [50, 100],
    "sl_atr_mult": [1.0, 1.5, 2.0],
}


class MyStrategy(BaseStrategy):
    """[填这里 2/5] 一句话写清这个策略是什么（会显示在策略库里）。"""

    # 策略库里显示的名字（中文即可）。
    name = "我的策略（模板）"
    description = "[填这里] 策略说明：原文来源、适用周期、入场/出场一句话概括。"
    default_params = DEFAULT_PARAMS
    param_grid = PARAM_GRID

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """把原文规则翻译到这里。

        输入 df 的列固定为：time, open, high, low, close, volume。
        必须返回 df 的副本，并带三列：
            signal   : 1 做多 / -1 做空 / 0 无信号
            sl_price : 硬止损价（无信号的行填 NaN）
            tp_price : 止盈价（无信号的行填 NaN）
        """
        # 永远先拿一个带空信号的副本，在它上面逐行/向量化地填信号，
        # 最后必须过 finalize_signals（它会清掉没有硬止损的信号）。
        out = self.empty_signals(df)
        if df is None or len(df) == 0:
            return self.finalize_signals(out)

        close = df["close"].astype(float)

        # --- 指标计算 -------------------------------------------------
        # [填这里 3/5] 把原文用到的指标在这里算出来（可直接用基类自带
        # 的 _ema / _atr，或 backend/app/indicators/library.py 里的
        # RSI / MACD / 布林带等——用哪个指标、什么参数，以原文为准）。
        ema_fast = _ema(close, int(self.get_param("ema_fast", 20)))
        ema_slow = _ema(close, int(self.get_param("ema_slow", 50)))
        atr_series = _atr(df, int(self.get_param("atr_period", 14)))

        # --- 入场条件 -------------------------------------------------
        # [填这里 4/5] 做多入场条件：把原文的做多规则逐条写成布尔条件。
        long_entry = (
            (ema_fast > ema_slow)
            & (ema_fast.shift(1) <= ema_slow.shift(1))  # 示例：金叉当根
        )
        # [填这里 4/5] 做空入场条件：把原文的做空规则逐条写成布尔条件。
        short_entry = (
            (ema_fast < ema_slow)
            & (ema_fast.shift(1) >= ema_slow.shift(1))  # 示例：死叉当根
        )

        signal = pd.Series(0, index=df.index, dtype=int)
        signal = signal.mask(long_entry.fillna(False), 1)
        signal = signal.mask(short_entry.fillna(False), -1)
        out["signal"] = signal

        # --- 止损 / 止盈 ----------------------------------------------
        # [填这里 5/5] 按原文的 SL/TP 方式给每个信号算价位：
        # 固定点数、ATR 倍数、前高前低、百分比……原文怎么写就怎么算。
        # 下面是 ATR 倍数的示例写法（基类自带 sl_tp_from_atr）。
        sl_mult = float(self.get_param("sl_atr_mult", 1.5))
        tp_mult = float(self.get_param("tp_atr_mult", 3.0))
        for idx in out.index[out["signal"] != 0]:
            direction = int(out.at[idx, "signal"])
            sl, tp = self.sl_tp_from_atr(
                float(close.at[idx]), float(atr_series.at[idx]),
                direction, sl_mult=sl_mult, tp_mult=tp_mult,
            )
            out.at[idx, "sl_price"] = sl
            out.at[idx, "tp_price"] = tp

        # 必须以 finalize_signals 收尾：统一类型，并清掉没有硬止损的信号。
        return self.finalize_signals(out)

    # 持仓管理（可选）：需要移动止损/保本时重写 on_tick，只动自己 Magic
    # 的持仓；不需要就删掉这个方法（基类默认什么都不做）。
    def on_tick(self, tick: dict, open_positions: list) -> list:
        return []
