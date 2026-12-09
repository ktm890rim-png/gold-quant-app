# awesome-claude-trading 策略筛选报告（XAUUSD）

- 来源：RitOnchain/awesome-claude-trading（https://github.com/RitOnchain/awesome-claude-trading，2026-12-08 建仓，免费开源；代码 MIT / 内容 CC BY 4.0，非 Anthropic 官方）
- 日期：2026-12-09
- 数据：`~/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261123.csv`，已校验 35,756 根 M5（2026-05-24 22:00 UTC → 2026-11-23 01:35 UTC），时间单调、OHLC 无违规；间断为每日休市（65 分钟）与周末。由 M5 重采样出 D1（131 根）/ H1（2,981 根）。
- 成本口径：0.02 手（每点 2U，1 点 = 价格变动 1.0），手续费 0.36U/笔，点差假设往返合计 0.30 价格单位（=0.60U/笔）。敏感性：点差放大到 0.50 时头部候选 PF 仅降 0.02（见文末）。
- 执行规则：信号收线确认、下一根开盘成交、无未来函数；每单带硬止损 = 2×ATR(14)（信号周期），止损与信号翻转同根触发时按止损先行（保守）。原文策略页均未定义止损，ATR 止损是本报告统一加的风险层，已标注。
- 适配声明：仓库策略多为月频/横截面组合规则。单品种化与周期降尺度（月→日/小时）是本报告的适配动作，逐条标注；参数取原文给出的数字（如 50 日均线、5 日回望、月初月末窗口），未做调参优化。所有数字为本报告实测，未引用仓库自带回测。
- 样本期背景：金价 4,538 → 3,604，整体单边下跌约 20%。做空/趋势类占便宜、纯多头吃亏，结论须带这个前提看。

## 一、44 个策略全清单与去留

保留 = 进入候选回测（单品种价格类规则可适配）；剔除理由一句。

### Equities（20）

| 策略 | 原论文 | 去留 | 理由 |
|---|---|---|---|
| Cross-sectional momentum | Jegadeesh & Titman (1993), JF | 剔除 | 股票横截面选股，单品种无截面 |
| Short-term reversal | Jegadeesh (1990), JF; Lehmann (1990), QJE | **保留** | 5 日收益反转可单品种化（均值回归） |
| Value (book-to-market) | Fama & French (1992), JF | 剔除 | 需账面市值比基本面数据 |
| Size (small-cap) | Banz (1981), JFE | 剔除 | 市值横截面，黄金无此概念 |
| Low-volatility anomaly | Ang et al. (2006), JF | 剔除 | 股票池内按波动率选股 |
| Betting against beta | Frazzini & Pedersen (2014), JFE | 剔除 | 需个股 beta 横截面+杠杆组合 |
| Quality / gross profitability | Novy-Marx (2013), JF | 剔除 | 需财报盈利数据 |
| Piotroski F-score | Piotroski (2000), JAR | 剔除 | 会计指标清单，黄金无财报 |
| Accrual anomaly | Sloan (1996), TAR | 剔除 | 需应计项目财报数据 |
| Asset-growth effect | Cooper et al. (2008), JF | 剔除 | 需资产负债表数据 |
| 52-week-high momentum | George & Hwang (2004), JF | 剔除 | 原文规则为横截面排名（前/后 30%），且 252 日回望超出本数据 131 个交易日 |
| Post-earnings drift (PEAD) | Bernard & Thomas (1989), JAR | 剔除 | 需财报发布事件 |
| Earnings-announcement premium | Barber et al. (2013), JFE | 剔除 | 需财报日历事件 |
| Residual momentum | Blitz et al. (2011), JEF | 剔除 | 需因子模型剥离个股残差，横截面 |
| Industry momentum | Moskowitz & Grinblatt (1999), JF | 剔除 | 行业轮动，需多行业标的 |
| Turn-of-the-month | Ariel (1987), JFE | **保留** | 日历效应，单品种可跑 |
| Overnight vs intraday | Lou, Polk & Skouras (2019), JFE | **保留** | 时段收益分解，黄金有日休市段可测 |
| Pairs trading | Gatev et al. (2006), RFS | 剔除 | 需配对标的，本任务单品种 XAUUSD |
| PCA statistical arbitrage | Avellaneda & Lee (2010), QF | 剔除 | 需股票池 PCA 因子 |
| Short-interest signal | Boehmer et al. (2010), JFE | 剔除 | 需做空兴趣另类数据 |

### Multi-asset（7）

| 策略 | 原论文 | 去留 | 理由 |
|---|---|---|---|
| Time-series momentum | Moskowitz, Ooi & Pedersen (2012), JFE | **保留** | 单市场自身趋势，天然适配单品种 |
| Trend-filter (10-month SMA) | Faber (2007), JWM | **保留（降尺度）** | 原文 10 月均线超出数据长度，降为 50 日 SMA 观察，已标注 |
| Dual momentum | Antonacci (2014), McGraw-Hill | 剔除 | 需美股/国际股/债券三资产比较 |
| Value + momentum everywhere | Asness et al. (2013), JF | 剔除 | 多资产类别横截面+价值数据 |
| Risk parity | Asness et al. (2012), FAJ | 剔除 | 多资产风险配比，非单品种信号 |
| Volatility-managed portfolios | Moreira & Muir (2017), JF | **保留（仓位层）** | 非入场信号，作为仓位缩放层叠加测试 |
| Halloween (Sell in May) | Bouman & Jacobsen (2002), AER | 剔除 | 股票半年季节效应，样本仅 6 个月无法检验 |

### Commodities（3）

| 策略 | 原论文 | 去留 | 理由 |
|---|---|---|---|
| Commodity carry (term structure) | Koijen et al. (2018), JFE | 剔除 | 需期货期限结构（升贴水）数据 |
| Commodity momentum | Erb & Harvey (2006), FAJ | 剔除 | 原文为商品池横截面（前/后三分之一）；单品种形态即 TSMOM，已由 TSMOM 覆盖 |
| Commodity skewness | Fernandez-Perez et al. (2018), JBF | 剔除 | 商品池横截面按偏度排序 |

### Currencies（4）

| 策略 | 原论文 | 去留 | 理由 |
|---|---|---|---|
| FX carry trade | Lustig et al. (2011), RFS | 剔除 | 需多币种利率差 |
| Dollar carry | Lustig et al. (2014), JFE | 剔除 | 需美国与他国利差数据 |
| Currency momentum | Menkhoff et al. (2012), JFE | 剔除 | 货币池横截面；单品种形态即 TSMOM，已覆盖 |
| Currency value (PPP) | Menkhoff et al. (2017), RFS | 剔除 | 需购买力平价基本面数据 |

### Options & volatility（3）

| 策略 | 原论文 | 去留 | 理由 |
|---|---|---|---|
| Volatility risk premium | Carr & Wu (2009), RFS | 剔除 | 期权卖方策略，Gold Quant 无期权通道 |
| VIX futures basis | Simon & Campasano (2014), JD | 剔除 | 需 VIX 期货数据 |
| Dispersion trading | Driessen et al. (2009), JF | 剔除 | 指数/个股期权相关性交易 |

### Crypto（3）

| 策略 | 原论文 | 去留 | 理由 |
|---|---|---|---|
| Crypto trend following | Liu & Tsyvinski (2021), RFS | **保留** | 价格>50 日均线持仓，单品种规则可直译黄金 |
| Crypto factors | Liu, Tsyvinski & Wu (2022), JF | 剔除 | 加密横截面因子 |
| Funding-rate basis | He et al. (2022), arXiv | 剔除 | 永续合约资金费率，加密专属 |

### Market microstructure（4）

| 策略 | 原论文 | 去留 | 理由 |
|---|---|---|---|
| Market making | Avellaneda & Stoikov (2008), QF | 剔除 | 需订单簿 tick 级数据与做市通道 |
| Order-book imbalance | Cont et al. (2014), JFEcon | 剔除 | 需订单簿数据，M5 无此信息 |
| Optimal execution | Almgren & Chriss (2001), JR | 剔除 | 大单执行算法，非方向策略 |
| Prediction-market mispricing | Wolfers & Zitzewitz (2004), JEP | 剔除 | 预测市场专属 |

**汇总：44 个中保留 7 个策略族进入回测**（TSMOM、趋势过滤/Crypto 趋势合并同类、短期反转、月初效应、隔夜/日内分解、波动率仓位层），其余 37 个剔除。

## 二、候选策略原文要点

1. **Time-series momentum**（multi-asset/time-series-momentum.md）：信号 = 过去 12 个月收益符号（或 1/3/12 月混合）；仓位按目标年化波动约 10% 缩放；月度调仓。失效：无趋势震荡年长期跑输。适配：12 月回望超出数据，用原文混合中的 1 月（21 日）/3 月（63 日）两档；另测 H1 降尺度 24h/72h。
2. **Trend-filter asset allocation**（multi-asset/trend-filter-asset-allocation.md）：月末检查，价格 > 10 月 SMA 持有、否则现金。失效：横盘反复打脸。适配：10 月 SMA 数据不足，降为 50 日 SMA（约 10 周）多/空仓。
3. **Crypto trend following**（crypto/crypto-trend-following.md）：价格 > 50 日均线才持有；仓位按约 40% 年化波动缩放。失效：历史短、 regime 切换大。与第 2 条同为均线趋势过滤，合并测试：D1 版即 SMA50 多/空仓，另测 H1 版 50 根均线多/空仓与多空双向。
4. **Short-term reversal**（equities/short-term-reversal.md）：按过去 5 日收益排名，做多最弱 20%、做空最强 20%，持有一周；原文警告换手大、成本可吃掉全部优势。适配：单品种取 5 日收益符号反向、每周调仓；另测 H1 版 24h 反转。
5. **Turn-of-the-month**（equities/turn-of-the-month.md）：月末前 2 个交易日收盘买入，次月第 3 个交易日收盘卖出，其余时间空仓。失效：日历效应易数据挖掘。原样测试（样本内约 6 个月）。
6. **Overnight vs intraday**（equities/overnight-vs-intraday.md）：分解隔夜（昨收→今开）与日内（今开→今收）收益；原文警告每日两次点差成本。适配：以黄金每日休市段为"隔夜"，两条腿分别做多测试。注意：隔夜腿持仓跨休市跳空，**无法执行硬止损**。
7. **Volatility-managed portfolios**（multi-asset/volatility-targeting.md）：仓位 = 目标波动/近期波动（20 日 EWMA），上限 1.5×。适配：叠加在 TSMOM-D1-21d 上，手数在 0.01–0.03 间缩放（0.02 手基准），目标年化波动 10%。

未定义项：各页均未定义止损与单品种仓位上限（已按上文统一风险层处理并标注）；TSMOM 的 EWMA 衰减参数原文未给（用 20 日等权波动替代，已标注）。无因规则未定义而降级「待澄清」的候选；52-week-high 与 10 月 SMA 属数据长度不足，分别剔除/降尺度并标注。

## 三、回测结果（0.02 手，每点 2U，含点差 0.30 + 手续费 0.36U/笔）

| 策略（适配形态） | 方向 | 交易数 | 胜率 | PF | 净盈亏 U | 最大回撤 U | 止损出场 |
|---|---|---|---|---|---|---|---|
| TrendMA50-H1 多空（趋势过滤/Crypto 趋势降尺度） | 多空 | 195 | 22.1% | **1.37** | +1,577 | -832 | 16 |
| TSMOM-H1-72h | 多空 | 159 | 31.4% | **1.31** | +1,243 | -789 | 32 |
| Reversal-H1-24h | 多空 | 117 | 40.2% | 1.18 | +873 | -1,074 | 69 |
| TSMOM-H1-24h | 多空 | 288 | 33.3% | 1.12 | +684 | -1,528 | 35 |
| TSMOM-D1-21d | 多空 | 11 | 36.4% | 2.37 | +1,062 | -379 | 1 |
| TSMOM-D1-21d + 波动率仓位层 | 多空 | 11 | 36.4% | 2.36 | +529 | -190 | 1 |
| Reversal-5d 周频 | 多空 | 19 | 47.4% | 1.47 | +996 | -552 | 7 |
| Turn-of-the-month | 多 | 11 | 45.5% | 2.19 | +619 | -395 | 4 |
| OvernightGap 多（休市跳空段） | 多 | 104 | 82.7% | 3.49 | +279 | -52 | 0（无止损） |
| TrendMA50-H1 多/空仓 | 多 | 96 | 15.6% | 0.98 | -52 | -940 | 11 |
| TrendFilter-SMA50D 多/空仓 | 多 | 2 | 50.0% | 0.32 | -71 | -104 | 0 |
| TSMOM-D1-63d | 多空 | 14 | 21.4% | 0.50 | -944 | -1,781 | 1 |
| Intraday 多（日内段） | 多 | 103 | 44.7% | 0.67 | -2,354 | -2,354 | 0 |

敏感性（标注观察，非调参）：点差假设 0.30→0.50 时，TrendMA50-H1 多空 PF 1.37→1.35，TSMOM-H1-72h PF 1.31→1.29，结论不变。

## 四、结论三档

### 可进模拟盘观察（PF>1.2、交易数≥50、回撤可控）
1. **TrendMA50-H1 多空**（H1 价格 vs 50 根均线，多空双向）：PF 1.37，195 笔，净 +1,577U。**但最大回撤 -832U（0.02 手）超过模拟盘单策略 $500 分仓**，进模拟盘建议 0.01 手起（回撤约 -416U），或先与现有策略做相关性检查再定仓位。
2. **TSMOM-H1-72h**（过去 72 小时收益符号定方向）：PF 1.31，159 笔，净 +1,243U，回撤 -789U（0.02 手），同样建议 0.01 手观察。两条同为趋势族，相关性大概率高，二选一或错峰，不建议同时满仓。

### 观察级（PF 1.0–1.2，或 PF>1.2 但样本不足）
- Reversal-H1-24h（PF 1.18，117 笔）：均值回归与趋势族低相关，可作组合对冲观察；止损出场占 69/117，对止损距离敏感。
- TSMOM-H1-24h（PF 1.12，288 笔）：换手最高、回撤最深（-1,528U），边际。
- TSMOM-D1-21d（PF 2.37 但仅 11 笔）、Reversal-5d 周频（PF 1.47，19 笔）、Turn-of-the-month（PF 2.19，11 笔）：数字好看但样本太小，属"未证伪"而非"已验证"，只能观察不能据此进模拟盘。波动率仓位层把 TSMOM-D1 回撤从 -379U 压到 -190U，仓位层本身值得保留为通用组件。

### 淘汰 / 待核实
- 淘汰：TSMOM-D1-63d（PF 0.50）、TrendFilter-SMA50D（PF 0.32，仅 2 笔）、TrendMA50-H1 多/空仓（PF 0.98，纯多头在下跌样本期无优势）、Intraday 多（PF 0.67）。
- **待核实（不进档）**：OvernightGap 多 PF 3.49、胜率 82.7% 看似最佳，但本质是数据集每日休市重开跳空系统性为正（104 次跳空 86.5% 为正、均值 +1.82），且跨休市持仓无法执行硬止损，违反每单硬止损铁律。在核实交易商真实报价是否同样跳空之前，不建议进模拟盘；若交易商无此跳空，该边际不存在。

## 五、风险提示

- 样本仅约 6 个月且单边下跌，趋势做空占便宜；换到震荡/上涨段结果可能反转。头部两条的胜率仅 22–31%，靠盈亏比赚钱，心理与连续亏损段（回撤 -800U 级别）须先有预期。
- 回撤数字以 0.02 手计；模拟盘 $500/策略分仓下必须降手数或先做组合回测。
- 本报告只做筛选与回测，未修改 Gold Quant 模拟盘代码，未加入任何策略；进模拟盘由主 agent 决定，模块搭建归 Codex。
