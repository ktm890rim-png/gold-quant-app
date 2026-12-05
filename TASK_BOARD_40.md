# 40 个分工任务板 — gold-quant-app

## 后端 / 网关（1-22）
1. README.md（搭建、安全规则、运行方式）
2. backend 入口 main.py + requirements
3. backend API routes（策略/回测/风控/持仓接口层）
4. core/risk_manager.py 风控熔断器
5. core/scheduler.py + core/auto_trader.py 全自动交易引擎：新K线闭合→跑全部启用策略指标→出信号→风控过检→自动下单→持仓管理（移动止损/保本/止盈止损）→记录与通知；同策略同方向不重复开仓（Magic 隔离）
6. core/config.py 配置与环境变量（默认 DRY_RUN）
7. strategies/base.py 策略基类
8. strategies/orb_breakout.py 开盘区间突破
9. strategies/ema_atr_trend.py EMA+ATR 趋势
10. strategies/bollinger_reversion.py 布林带回归
11. strategies/session_breakout.py 伦敦/纽约时段突破
12. strategies/atr_trailing.py ATR 移动止损组件
13. strategies/registry.py 策略注册表（Magic/默认参数/寻优网格）
14. backtest/engine.py 回测引擎（净值/回撤/PF/夏普）
15. backtest/mining.py 参数寻优 Top10 + 部署建议
16. backtest/ai_generator.py 自然语言→策略（安全模板映射，不执行生成代码）
17. backtest/data_validation.py 行情数据校验
18. demo_backtest.py 一键演示回测出报告
19. mt5-gateway/mt5_connector.py 连接/重连/心跳/同步
20. mt5-gateway/order_executor.py 点差保护/硬止损/手数上限下单
21. mt5-gateway/tick_streamer.py Tick/K线推送
22. mt5-gateway/run_gateway.py 全自动主循环入口：连 MT5→推进行情→驱动 auto_trader 持续自动交易（默认 DRY_RUN 模拟，实盘须显式开 GOLDQUANT_LIVE=1＋App 内总开关）

## 测试（23-26）
23. tests/test_strategies.py
24. tests/test_risk.py
25. tests/test_backtest.py
26. tests/test_gateway.py + run_tests.py

## 前端（27-35）
27. frontend 基础（package.json/tsconfig/vite）
28. src/services/api.ts
29. src/services/ws.ts
30. pages/Dashboard.tsx 看板+紧急平仓
31. pages/ChartView.tsx TradingView 图表
32. pages/StrategyLib.tsx 策略库+参数面板
33. pages/BacktestLab.tsx 回测实验室+报告
34. pages/SettingsRisk.tsx MT5绑定+风控设置
35. src/App.tsx + main.tsx + styles（导航壳）

## 手机主屏幕 PWA（36-38）
36. PWA manifest + 192/512/苹果图标
37. Service Worker 离线缓存 + 注册
38. index.html PWA 元标签 + 安装引导组件（iOS/Android 添加到主屏幕）

## 收尾（39-40）
39. docs/DEPLOY.md 部署文档（Windows VPS 跑 MT5 网关、后端、PWA 必须 HTTPS）
40. .gitignore + .env.example + dev 启动脚本

## 追加包 41-45（2026-12-05 18:10 用户令：指标要像 TradingView 一样在图上显示信号，各种搭配都搞好）
41. backend/app/indicators/library.py — 指标库：EMA/SMA/RSI/MACD/布林/ATR/VWAP/Donchian/Ichimoku/超级趋势，纯 pandas 计算
42. backend/app/indicators/combos.py — 指标搭配组合注册表：趋势组合/震荡组合/突破组合/SMC组合等预设 + 自定义组合信号（同源：图表显示、自动交易、回测共用同一套计算）
43. backend/app/api/indicator_routes.py — 指标序列/组合信号接口层（给前端画图用）
44. frontend-app/src/chart/ — indicators.ts（前端同款计算）+ overlays.ts（主图叠加线/买卖箭头标记/SL-TP线）+ IndicatorStudio.tsx（指标菜单：勾选/参数/颜色/搭配预设，像 TradingView 一样）
45. tests/test_indicators.py — 指标与组合测试

## 追加包 47-52（18:15 用户给的 V2 大纲参考，增量并入）
47. core/signal_engine.py — 标准化信号引擎：信号带方向/入场/SL/TP/置信度/理由/风险回报比 + 多周期共振 + 波动率过滤
48. core/news_filter.py — 新闻过滤：NFP/CPI/FOMC 等高影响事件前后暂停开单
49. core/orchestrator.py — 订单编排升级：分批止盈、保本、超时平仓、篮子管理（纯决策函数）
50. db/ 持久化与审计 — schema.sql + store.py（SQLite 默认，生产可换 PostgreSQL）+ core/audit_log.py 全程审计（信号/下单/拒绝原因）
51. core/symbols.py + core/accounts.py — 多品种（XAUUSD+EURUSD/GBPUSD/USDJPY 等，参数独立）+ 多账户（纸/实盘隔离）
52. 前端：pages/SignalPanel.tsx 实时信号面板（方向/置信度/理由/RR/历史回放）+ theme-gold.css 暖墨+古董金主题（金哨风）
58. 移植用户既有策略：旧 Luna 体系 ma_cross.py 与 BBAWE 融合（maxbb_fusion）移植进新库 strategies/ma_cross.py + strategies/bbawe_fusion.py

## 追加包 53-57（18:17 用户令：App 间接链接 Codex/Muse/Grok 等 AI API，实时 AI 分析）
53. ai/providers.py — AI 供应商抽象：Codex 走真实 Codex CLI（星驰，合规不伪造客户端）、Grok 走 xAI API、Muse/其他走可配置兼容端点；key 只读 env，未配置自动禁用不报错
54. ai/analyst.py — 实时分析服务：闭合K线/信号事件时组装行情+指标+持仓上下文 → AI 出结构化判断（趋势/置信度/风险/建议）；限流+缓存，不逐 tick 烧钱；AI 只给分析与建议、或作可选确认门，订单仍必过风控
55. api/ai_routes.py — AI 接口：供应商状态、立即分析、最新分析、AI 门模式开关
56. 前端 pages/AiPanel.tsx + services/ai.ts — 多 AI 分析面板：各家判断并排、状态灯、立即分析按钮、AI 门开关
57. tests/test_ai.py — AI 层测试（假传输、无网络）

## 追加包 59-61（18:20-18:22 用户令：科技感/先进前沿 + MT5 登录交易商账号）
59. theme-future.css + fx/FutureFx.tsx — 前沿视觉层：玻璃拟态、金色霓虹光晕、极光动态背景、行情跑马灯、数字滚动统计卡、价格闪烁动画（叠加在暖墨古董金之上）
60. mt5-gateway/login_manager.py + api/gateway_routes.py — MT5 交易商账号登录：mt5.login() 登录/登出/状态/重连，密码只在内存、不落盘不进日志，主密码/只读投资者密码自动识别并警告
61. services/gateway.ts + pages/Mt5LoginPanel.tsx — 登录面板：服务器/账号/密码、连接状态卡（余额/净值/杠杆）、只读警告，密码提交后立即清空、不存手机

## 总装包 62（用户令：策略冻结——不注册任何新策略，只把 App 本身接完）
- 前端接线：main.tsx 主题顺序 styles→gold→future；App 外壳挂 gq-gold-theme+gq-future、极光背景、行情跑马灯；新增页签「信号」「AI分析」；MT5 登录面板进设置页；图表页接指标工作室（叠加层+买卖标记+持仓线）；仪表盘关键数字换光晕统计卡
- 后端接线：main.py 挂载 indicators/ai/gateway 三组路由；网关登录管理器接入 gateway_routes；/signals 标准化信号接口；用户策略目录接入策略列表（当前为空，等用户给策略）
- Codex 基础设施模块并入：notify→core/notify.py、journal→core/trade_journal.py、position_sizing→core/position_sizing.py（策略类文件不并入、不注册，遵冻结令）
- 验收：compileall + 全部测试（含 test_ai）+ 前端构建 + 后端导入冒烟

## 追加包 63-66（18:27 用户令：AI 全连接 + 模拟盘 + 半自动/手动开平仓）
63. core/paper_account.py + api/paper_routes.py — 内置模拟盘：虚拟账户/模拟成交/持仓/重置，不连 MT5 也能全功能跑
64. core/trading_mode.py + core/manual_trader.py + api/manual_routes.py — 三种模式（全自动/半自动/手动）：半自动信号进待确认队列、用户点同意才下单；手动开/平/改单全过风控（硬止损+手数顶）
65. services/manual.ts + pages/ManualTrade.tsx — 手动交易台：买卖大按钮、手数/止损止盈、逐单平仓/全平、待确认信号同意/拒绝、模式切换、模拟盘账户卡
66. AI 全连接收尾：/ai/test 连接自检（用户手动触发）+ AiPanel 测试按钮；三家状态实时可见

## 追加包 67-68（18:31 用户定总目标：整体达到全自动 AI 交易）
67. core/ai_auto_loop.py + api/auto_routes.py — AI 全自动闭环：闭合K线→信号引擎→AI研判→AI确认门→新闻过滤→风控→自动执行（默认模拟盘）→订单编排自动管仓→通知/日志/审计；/auto/start|stop|status
68. pages/AutoPilotPanel.tsx + App 页签「自动驾驶」— 闭环状态、每轮决策流水（信号/AI判断/放行或拦截原因）、启停开关

## 追加包 70-71（18:35 用户令：要像 Grok Bot 那样由智能体干活、要很先进）
70. ai/agents.py + api/agent_routes.py — 多智能体议会：分析师/策略师/新闻官/风控官/执行官/总指挥六个角色，各绑一家 AI、各有专属提示词，逐个发表意见、加权投票、总指挥裁决；风控官有一票否决；全程讨论实录可查；AI 不可用时议会弃权、规则路径继续
71. pages/AgentCouncil.tsx + services/agents.ts + App 页签「智能体」— 议会控制台：智能体卡片、讨论实录气泡、共识度仪表、否决高亮、手动召开一次议会
72.（待 67 落地后）议会接入全自动闭环作 AI 阶段（ai_stage: analyst|council 可切换）

## 追加包 73-74（18:38 用户令：智能体多加、做到最全面）
73. ai/agents_extra.py — 扩展智能体组：宏观经济、技术结构(SMC)、市场情绪、波动率、时段流动性（以上入决策议会投票）+ 数据质检（会前闸门）、持仓管理、组合相关性、复盘学习、策略挖掘（支持组，只顾问不投票）；总计 16 个智能体
74. 前端议会页分组展示（决策议会/支持组）+ 16 智能体 MOCK 名册

## 追加包 75-76（18:39 用户令：要有专门管理策略的智能体）
75. ai/strategy_manager.py + api/strategy_manager_routes.py — 策略总管智能体：给每个策略记成绩单（笔数/PF/回撤/近期衰减），管生命周期（启用/观察/暂停/退役建议）；纸交易里硬规则触发（回撤/PF 跌破线）可自动暂停并审计通知，软信号只出建议；上新/退役最终决定权在用户
76. services/strategyManager.ts + components/StrategyManagerPanel.tsx — 策略管理面板：成绩单、生命周期状态、建议清单（挂载进策略库页由总装完成）

## 追加包 77-78（18:41 用户令：要有专门挖掘市面好策略、优化自用的智能体）
77. ai/strategy_hunter.py + api/strategy_hunter_routes.py — 策略猎手：盯公开来源（开源 Pine/GitHub/公开文章，只用公开与开源授权、标注出处，不碰付费泄露代码）→ 提取规则成结构化规格 → 走入库通道归档 → 自家回测验证（不信原文数字）→ 参数优化 → 出采用/观察/淘汰建议给用户拍板
78. services/strategyHunter.ts + components/StrategyHunterPanel.tsx — 猎手面板：候选策略流水线看板（发现→规格→待编写→已回测→已优化→建议）、添加候选（链接或粘贴）、规格与建议展示
