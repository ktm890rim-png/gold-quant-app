# 黄金量化策略演示回测报告（XAUUSD）

- 生成时间：2026-12-05T10:24:00+00:00
- 运行模式：离线回测（PAPER / DRY_RUN），不连接 MT5、不下单。

## 数据集

- 数据文件：`/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261123.csv`
- 使用行数：35756（文件总行数：35756）
- 时间范围：2026-05-24 22:00:00+00:00 ～ 2026-11-23 01:35:00+00:00
- 标的：XAUUSD

## 数据校验

- 校验结论：✅ 通过（来源：app.backtest.data_validation.validate_ohlc）
- 无错误、无警告：时间单调递增、OHLC 关系合法、无零/负价格。

## 回测设置

- 初始资金：10000.00 USD；固定手数：0.01 手（XAUUSD 1.0 手 = 100 盎司）
- 成本：点差 0.3、滑点 0.05、每笔手续费 0.36 USD
- 执行口径：信号在下一根 K 线开盘成交；盘中先判止损、后判止盈；无硬止损的信号一律跳过。

## 策略绩效总览

| 策略 | Magic | 交易次数 | 总收益% | 最大回撤% | 胜率% | PF | 夏普 | 期末权益 | 建议 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| ORB Breakout | 51001 | 0 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 10000.00 | 不建议使用 |
| EMA ATR Trend | 51002 | 597 | -0.45 | 3.30 | 40.54 | 0.99 | -0.14 | 9954.65 | 不建议使用 |
| Bollinger Mean Reversion | 51003 | 675 | -3.34 | 4.04 | 41.48 | 0.91 | -1.07 | 9665.98 | 不建议使用 |
| Session Breakout | 51004 | 118 | -0.70 | 1.43 | 35.59 | 0.90 | -0.52 | 9929.96 | 不建议使用 |
| ATR Trailing Stop | 51005 | 0 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 10000.00 | 不建议使用 |

## 逐策略建议与理由

### ORB Breakout（key: orb_breakout，Magic: 51001）

- 策略说明：开盘区间突破策略：以开盘后一段时间（默认30分钟）形成的价格区间高低点为界，收盘价向上突破区间高点做多、向下突破区间低点做空，每个交易时段默认只取第一次突破，止损止盈按ATR或区间高度计算，每笔信号都带硬止损。
- 默认参数：`{"session_start": "08:00", "session_start_hour": 8, "session_start_minute": 0, "range_minutes": 30, "buffer_price": 0.0, "one_trade_per_session": true, "atr_period": 14, "sl_mode": "atr", "tp_mode": "rr", "atr_sl_mult": 1.5, "atr_tp_mult": 3.0, "rr_ratio": 2.0, "session_end": null, "buffer_atr_mult": 0.0, "allow_long": true, "allow_short": true, "require_close_breakout": true, "min_range_price": 0.0, "max_range_price": 0.0, "range_sl_mult": 1.0, "range_tp_mult": 2.0, "fallback_sl_price": 3.0, "fallback_tp_price": 6.0, "trailing_enabled": true, "breakeven_trigger_price": 3.0, "breakeven_offset_price": 0.1, "trailing_distance_price": 2.5, "trailing_atr_mult": 0.0}`
- 建议：**不建议使用**（REJECT）
  - 交易次数为 0，无交易样本，无法评估策略有效性，拒绝采用。

### EMA ATR Trend（key: ema_atr_trend，Magic: 51002）

- 策略说明：EMA趋势跟踪策略：快慢两条指数均线判断趋势方向，快线在慢线之上只做多、之下只做空，均线金叉/死叉或价格站上/跌破快线时入场，止损止盈按ATR倍数动态计算，适合黄金单边趋势行情，每笔信号都带硬止损。
- 默认参数：`{"ema_fast": 20, "ema_slow": 50, "atr_period": 14, "atr_sl_mult": 1.5, "atr_tp_mult": 3.0, "sl_atr_mult": 2.0, "tp_atr_mult": 3.0, "require_trend_filter": true, "use_slope_filter": true, "slope_lookback": 3, "min_atr": 0.0, "trail_atr_mult": 2.0, "trail_activation_atr": 1.0, "breakeven_atr": 1.0, "breakeven_buffer_atr": 0.1, "trail_min_step": 0.05}`
- 建议：**不建议使用**（REJECT）
  - 盈利因子 PF=0.99 < 1.10，盈利能力不足。
  - 最大回撤 3.30% ≤ 15%，回撤控制达到部署标准。
  - 交易次数 597 ≥ 30，样本量达到部署标准，统计结果较可信。
  - 夏普比率 -0.14 < 0.00，风险调整后收益为负或不足。
  - 总收益率 -0.45% ≤ 0，整体亏损。
  - 综合结论：至少一项核心指标未达到观察标准（PF、最大回撤、交易次数、夏普比率或总收益），拒绝采用该组参数。

### Bollinger Mean Reversion（key: bollinger_reversion，Magic: 51003）

- 策略说明：布林带均值回归策略：价格触及或跌破布林带下轨视为超卖、反弹做多，触及上轨视为超买、回落做空，目标位看向中轨附近，止损按ATR倍数设置，适合黄金震荡行情，每笔信号都带硬止损。
- 默认参数：`{"bb_period": 20, "bb_std": 2.0, "bollinger_period": 20, "bollinger_std": 2.0, "atr_period": 14, "atr_sl_mult": 1.5, "atr_tp_mult": 2.0, "sl_atr_mult": 1.5, "tp_atr_mult": 2.0, "rsi_period": 14, "use_rsi_filter": true, "rsi_oversold": 30.0, "rsi_overbought": 70.0, "require_reentry": true, "tp_at_middle": true, "use_breakeven": true, "be_trigger_r": 1.0, "be_offset_price": 0.0}`
- 建议：**不建议使用**（REJECT）
  - 盈利因子 PF=0.91 < 1.10，盈利能力不足。
  - 最大回撤 4.04% ≤ 15%，回撤控制达到部署标准。
  - 交易次数 675 ≥ 30，样本量达到部署标准，统计结果较可信。
  - 夏普比率 -1.07 < 0.00，风险调整后收益为负或不足。
  - 总收益率 -3.34% ≤ 0，整体亏损。
  - 综合结论：至少一项核心指标未达到观察标准（PF、最大回撤、交易次数、夏普比率或总收益），拒绝采用该组参数。

### Session Breakout（key: session_breakout，Magic: 51004）

- 策略说明：时段突破策略：以亚盘时段高低点为参考区间，伦敦/纽约时段内价格突破区间高点做多、跌破低点做空，并带时段过滤避免在流动性差的时段开仓，止损止盈按ATR倍数计算，每笔信号都带硬止损。
- 默认参数：`{"session": "london", "session_start_hour": 8, "session_end_hour": 17, "range_start_hour": 0, "range_end_hour": 7, "buffer_price": 0.1, "one_trade_per_session": true, "atr_period": 14, "atr_sl_mult": 1.5, "atr_tp_mult": 3.0, "sl_atr_mult": 1.5, "tp_atr_mult": 3.0, "min_range_bars": 3, "trade_start_hour": 7, "trade_end_hour": 22, "avoid_asia": true, "asia_start_hour": 0, "asia_end_hour": 9, "london_start_hour": 7, "require_close_break": true, "one_trade_per_day": true, "allow_long": true, "allow_short": true, "min_range_price": 0.0, "max_range_atr_mult": 0.0, "fallback_rr": 2.0}`
- 建议：**不建议使用**（REJECT）
  - 盈利因子 PF=0.90 < 1.10，盈利能力不足。
  - 最大回撤 1.43% ≤ 15%，回撤控制达到部署标准。
  - 交易次数 118 ≥ 30，样本量达到部署标准，统计结果较可信。
  - 夏普比率 -0.52 < 0.00，风险调整后收益为负或不足。
  - 总收益率 -0.70% ≤ 0，整体亏损。
  - 综合结论：至少一项核心指标未达到观察标准（PF、最大回撤、交易次数、夏普比率或总收益），拒绝采用该组参数。

### ATR Trailing Stop（key: atr_trailing，Magic: 51005）

- 策略说明：ATR移动止损策略组件：入场逻辑跟随趋势信号，持仓后通过on_tick按ATR倍数动态上移/下移止损，盈利达到激活距离后启动追踪，让利润奔跑同时锁定已有盈利；也可作为独立策略使用，初始止损同样为硬止损，绝不无止损持仓。
- 默认参数：`{"atr_period": 14, "atr_mult": 2.0, "trailing_atr_mult": 2.0, "activation_atr_mult": 0.0, "ema_period": 50, "atr_sl_mult": 1.5, "atr_tp_mult": 3.0, "sl_atr_mult": 1.5, "tp_atr_mult": 3.0, "atr_multiplier": 2.0, "trail_mult": 2.0, "min_step": 0.1, "use_breakeven": false, "breakeven_trigger_atr": 1.0, "breakeven_offset": 0.0, "default_atr": null}`
- 建议：**不建议使用**（REJECT）
  - 交易次数为 0，无交易样本，无法评估策略有效性，拒绝采用。

## 参数寻优（小规模网格）

### ORB Breakout（key: orb_breakout）

- 寻优网格：`{"range_minutes": [15, 30, 60], "atr_sl_mult": [1.0, 1.5, 2.0], "rr_ratio": [1.5, 2.0, 3.0], "buffer_price": [0.0, 0.3]}`

| 排名 | 参数 | 评分 | 总收益% | 最大回撤% | PF | 交易次数 |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | `{"atr_sl_mult": 1.0, "buffer_price": 0.0, "range_minutes": 15, "rr_ratio": 1.5}` | -9999.00 | 0.00 | 0.00 | 0.00 | 0 |
| 2 | `{"atr_sl_mult": 1.0, "buffer_price": 0.0, "range_minutes": 15, "rr_ratio": 3.0}` | -9999.00 | 0.00 | 0.00 | 0.00 | 0 |
| 3 | `{"atr_sl_mult": 1.0, "buffer_price": 0.0, "range_minutes": 30, "rr_ratio": 2.0}` | -9999.00 | 0.00 | 0.00 | 0.00 | 0 |
| 4 | `{"atr_sl_mult": 1.0, "buffer_price": 0.0, "range_minutes": 60, "rr_ratio": 1.5}` | -9999.00 | 0.00 | 0.00 | 0.00 | 0 |
| 5 | `{"atr_sl_mult": 1.0, "buffer_price": 0.0, "range_minutes": 60, "rr_ratio": 3.0}` | -9999.00 | 0.00 | 0.00 | 0.00 | 0 |

### EMA ATR Trend（key: ema_atr_trend）

- 寻优网格：`{"ema_fast": [10, 20, 30], "ema_slow": [40, 50, 100], "atr_period": [14], "sl_atr_mult": [1.5, 2.0, 2.5], "tp_atr_mult": [2.0, 3.0, 4.0]}`

| 排名 | 参数 | 评分 | 总收益% | 最大回撤% | PF | 交易次数 |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | `{"atr_period": 14, "ema_fast": 10, "ema_slow": 100, "sl_atr_mult": 2.5, "tp_atr_mult": 2.0}` | 2.73 | 1.78 | 2.32 | 1.08 | 494 |
| 2 | `{"atr_period": 14, "ema_fast": 10, "ema_slow": 100, "sl_atr_mult": 2.0, "tp_atr_mult": 2.0}` | 2.13 | 1.53 | 2.48 | 1.07 | 529 |
| 3 | `{"atr_period": 14, "ema_fast": 30, "ema_slow": 50, "sl_atr_mult": 2.5, "tp_atr_mult": 2.0}` | 1.91 | 1.57 | 2.93 | 1.07 | 484 |
| 4 | `{"atr_period": 14, "ema_fast": 20, "ema_slow": 100, "sl_atr_mult": 2.0, "tp_atr_mult": 2.0}` | 1.03 | 0.87 | 2.04 | 1.04 | 422 |
| 5 | `{"atr_period": 14, "ema_fast": 10, "ema_slow": 100, "sl_atr_mult": 1.5, "tp_atr_mult": 2.0}` | 0.99 | 0.81 | 1.72 | 1.04 | 571 |

## 结论

- 本轮没有策略达到「建议模拟部署」标准，请勿据此上线任何策略。
- 以上结果仅基于历史数据回测，不代表未来收益；实盘前必须经过模拟盘验证，且实盘须显式开启 GOLDQUANT_LIVE=1 并打开应用内总开关。
- 风控红线：每笔订单必须带硬止损；单笔手数不超过 0.03 手；单日亏损达到 3% 熔断停机。
