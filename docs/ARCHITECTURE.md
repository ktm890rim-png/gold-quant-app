# Gold Quant App 架构（规格与当前仓库边界）

依据：根目录 `CODEX_TASK.md`、`TASK_BOARD_40.md`（含追加包 41–78）及实际目录、源码静态核对。本文描述目标架构，不代表实盘验收结果。“源码可见”仅表示存在实现；运行集成、券商成交与未验证能力统一标为 **设计/待验**。

## 三层结构

| 层 | 实际目录 | 职责与边界 |
| --- | --- | --- |
| 展示层 | `frontend-app/` | React/TypeScript PWA；页面经 `src/services/` 调 REST/WS，显示账户、行情、信号、AI、议会与控制按钮；MOCK/离线缓存不能作为交易事实。 |
| 业务与决策层 | `backend/app/` | FastAPI 接口、指标/策略/回测、信号、AI、交易模式、风控、模拟执行、管仓、审计。核心按规格以 pandas/numpy/stdlib 为主，FastAPI 可选导入。 |
| 行情与执行层 | `mt5-gateway/` | 与 Windows MT5 终端同机，连接、同步、读取 Tick/K线、校验并发送订单；无终端时可降级 stub/DRY_RUN。跨主机传输及完整实盘链路为设计/待验。 |

```mermaid
flowchart TD
    UI[React PWA / services] -->|REST / WS| API[FastAPI / api]
    MT5[Windows MT5] <--> GW[mt5-gateway]
    GW -. 行情接入：设计/待验 .-> LOOP[AI 全自动闭环]
    API --> LOOP
    LOOP --> SIGNAL[指标 / 策略 / 标准信号]
    SIGNAL --> AI[分析师或智能体议会]
    AI --> RISK[新闻 / 模式 / 硬风控]
    RISK --> PAPER[PaperAccount 默认执行]
    RISK -. 注入真实执行器：设计/待验 .-> GW
    LOOP --> LOG[审计 / 通知 / 成交日志]
```

图为目标关系；当前主应用 `main.py` 明确挂载基础 routes 以及 indicators/ai/gateway/signal 四组路由，未挂载 auto/agent/paper/manual/feed/策略总管/猎手等路由。`/ws/xauusd` 当前发送 `stub=true` 演示行情。`run_gateway.py` 驱动 `AutoTrader`，不是 `AiAutoLoop`；不能把两条路径当成共享进程状态的单一服务。`main.py` 登录管理器动态加载路径与实际根目录 `mt5-gateway/` 的对应关系也须部署验证。

## 模块地图（一行一个模块）

以下路径已通过目录与文件清单确认；职责按任务规格及源码标注，不以文件存在证明运行接线完成。Python 包 `__init__.py` 为包入口。

### 后端入口与接口

- `backend/app/main.py` — FastAPI 创建、可选路由加载、网关登录适配、健康检查与 stub WS。
- `backend/app/api/routes.py` — 基础策略/账户/持仓/回测/寻优/风控/panic/规则自动交易接口。
- `backend/app/api/indicator_routes.py` — 指标目录、指标序列、组合信号接口。
- `backend/app/api/signal_routes.py` — 标准化信号查询与计算接口。
- `backend/app/api/ai_routes.py` — AI 供应商状态、自检、分析、最新结果和确认门接口。
- `backend/app/api/gateway_routes.py` — MT5 登录、登出、状态、重连接口。
- `backend/app/api/auto_routes.py` — AI 闭环启停、状态、闭合K线输入和决策流水，主应用接线设计/待验。
- `backend/app/api/agent_routes.py` — 议会名册、支持组、讨论和实录，主应用接线设计/待验。
- `backend/app/api/paper_routes.py` — 模拟账户、持仓、重置和价格更新，主应用接线设计/待验。
- `backend/app/api/manual_routes.py` — 手动开平改单、半自动队列审批、交易模式，主应用接线设计/待验。
- `backend/app/api/strategy_manager_routes.py` — 策略成绩单、评审、建议、生命周期状态，主应用接线设计/待验。
- `backend/app/api/strategy_hunter_routes.py` — 候选发现、规格提取、入库、回测/优化记录和建议，主应用接线设计/待验。
- `backend/app/api/feed_routes.py` — 历史行情回放及 feed 状态；需注入 sink，主应用接线设计/待验。
- `backend/app/api/health_routes.py` — 扩展存活/就绪/版本检查，主应用接线设计/待验。

### 决策、执行与运行支持

- `backend/app/core/config.py` — 环境配置、MT5/风控/回测配置与默认 DRY_RUN。
- `backend/app/core/risk_manager.py` — 硬止损、手数/总手数/持仓/点差限制、日亏损熔断与 panic 计划。
- `backend/app/core/scheduler.py` — 按 Magic 编排策略，统一启停与 panic。
- `backend/app/core/auto_trader.py` — 规则策略闭合K线执行、去重与逐 Tick 持仓管理。
- `backend/app/core/ai_auto_loop.py` — 信号、新闻、AI、模式、风控、执行和管仓闭环。
- `backend/app/core/signal_engine.py` — 方向、入场、SL/TP、置信度、理由、RR、多周期与波动率过滤。
- `backend/app/core/news_filter.py` — NFP/CPI/FOMC 等高影响事件禁开单窗口；新闻数据完整性设计/待验。
- `backend/app/core/orchestrator.py` — 分批止盈、保本、超时退出与篮子管理的纯决策动作。
- `backend/app/core/paper_account.py` — 内置模拟账户、虚拟成交/持仓、价格推进与 JSON 状态持久化。
- `backend/app/core/trading_mode.py` — auto/semi/manual 进程内模式开关。
- `backend/app/core/manual_trader.py` — 风控约束下手动交易与有期限的待确认队列。
- `backend/app/core/accounts.py` — 多账户与纸/实盘隔离模型，部署隔离效果设计/待验。
- `backend/app/core/symbols.py` — 多品种独立参数定义。
- `backend/app/core/position_sizing.py` — 仓位计算支持，不得越过硬手数上限。
- `backend/app/core/audit_log.py` — 结构化审计、敏感字段脱敏、可选 JSONL/Store 输出。
- `backend/app/core/trade_journal.py` — 成交汇总与按 UTC 日期的报告导出。
- `backend/app/core/notify.py` — 交易、拒单、熔断等通知支持，实际通知投递设计/待验。
- `backend/app/core/bar_feed.py` — 历史K线读取、回放与订阅分发，实际实时 feed 接线设计/待验。
- `backend/app/core/rate_guard.py` — 频率限制支持，生产接入设计/待验。
- `backend/app/core/backup.py` — 白名单状态文件备份/恢复支持，运行调度设计/待验。
- `backend/app/core/daily_report.py` — 日报生成支持，运行调度设计/待验。
- `backend/app/db/schema.sql` — 持久化与审计表结构，规格允许生产迁移 PostgreSQL。
- `backend/app/db/store.py` — SQLite Store，默认内存库；生产数据库路径及全链路写入设计/待验。

### 策略、指标、回测与 AI

- `backend/app/strategies/base.py` — `generate_signals(df)` 和 `on_tick` 策略契约。
- `backend/app/strategies/registry.py` — 内置策略类、Magic、默认参数、寻优网格注册表。
- `backend/app/strategies/orb_breakout.py` — 开盘区间突破。
- `backend/app/strategies/ema_atr_trend.py` — EMA 趋势与 ATR 止损止盈。
- `backend/app/strategies/bollinger_reversion.py` — 布林带均值回归。
- `backend/app/strategies/session_breakout.py` — 伦敦/纽约时段突破。
- `backend/app/strategies/atr_trailing.py` — ATR 跟踪止损组件及包装策略。
- `backend/app/strategies/ma_cross.py` — 既有 MA 交叉策略移植文件，启用以注册表/冻结要求为准。
- `backend/app/strategies/bbawe_fusion.py` — 既有 BBAWE 融合移植文件，启用以注册表/冻结要求为准。
- `backend/app/strategies/user_registry.py` — 用户策略目录接入与列表支持。
- `backend/app/strategies/user_lib/` — 用户策略包及 `_TEMPLATE.py` 模板；不是自动批准新策略。
- `backend/app/indicators/library.py` — EMA/SMA/RSI/MACD/布林/ATR/VWAP/Donchian/Ichimoku/超级趋势计算。
- `backend/app/indicators/combos.py` — 指标组合与预设信号；图表/回测/交易同源是规格目标，跨端一致性设计/待验。
- `backend/app/backtest/engine.py` — 下一根开盘成交、同K线 SL 优先、成本与净值/回撤/PF/夏普指标。
- `backend/app/backtest/mining.py` — 参数网格 Top10、回撤惩罚及中文部署建议。
- `backend/app/backtest/ai_generator.py` — 自然语言映射已有安全模板，返回代码文本，禁止执行生成代码。
- `backend/app/backtest/data_validation.py` — OHLC 时间序列、缺口、价格范围和零价校验。
- `backend/app/demo_backtest.py` — 全注册策略演示回测、部分寻优及 report.json/report.md 输出。
- `backend/app/ai/providers.py` — Codex CLI、xAI Grok、Muse/兼容端点抽象，未配置禁用。
- `backend/app/ai/analyst.py` — 行情/指标/仓位上下文分析、结构化判断、缓存限流和可选确认门。
- `backend/app/ai/agents.py` — 基础六角色议会、供应商绑定、加权意见、风控否决与总指挥裁决。
- `backend/app/ai/agents_extra.py` — 五个扩展决策角色与五个支持角色、会前数据质检。
- `backend/app/ai/strategy_manager.py` — 策略成绩单、生命周期建议及纸交易硬规则自动暂停。
- `backend/app/ai/strategy_hunter.py` — 公开策略候选、出处/规则规格、入库流水线及采用建议。

### 网关

- `mt5-gateway/mt5_connector.py` — 初始化、重连、心跳、账户/持仓同步及无 MT5 降级。
- `mt5-gateway/order_executor.py` — 点差点数、SL、手数、Magic 与 DRY_RUN 校验执行。
- `mt5-gateway/tick_streamer.py` — Tick/K线轮询与回调/生成器。
- `mt5-gateway/login_manager.py` — MT5 登录/登出/重连、内存密码与只读账户识别。
- `mt5-gateway/run_gateway.py` — 终端旁规则自动交易主循环、心跳、停止/紧急文件与优雅退出。

### 前端与支撑目录

- `frontend-app/src/main.tsx` — React 入口与 styles→gold→future 主题加载。
- `frontend-app/src/App.tsx` — 页签、模式徽章、背景与报价跑马灯；部分报价明确 MOCK。
- `frontend-app/src/pages/Dashboard.tsx` — 仪表盘、账户/持仓、规则自动交易总开关与紧急平仓。
- `frontend-app/src/pages/ChartView.tsx` — 行情图表、指标叠加、信号和持仓线。
- `frontend-app/src/pages/StrategyLib.tsx` — 策略列表与参数展示。
- `frontend-app/src/pages/BacktestLab.tsx` — 回测实验室与报告。
- `frontend-app/src/pages/SettingsRisk.tsx` — 风控设置。
- `frontend-app/src/pages/Mt5LoginPanel.tsx` — 设置页中的 MT5 登录、账户状态与只读警告。
- `frontend-app/src/pages/SignalPanel.tsx` — 标准信号、理由、RR 与历史展示。
- `frontend-app/src/pages/AiPanel.tsx` — 供应商状态、自检、分析与 AI 门控制。
- `frontend-app/src/pages/AutoPilotPanel.tsx` — AI 闭环启停、执行器与决策流水。
- `frontend-app/src/pages/AgentCouncil.tsx` — 议会角色、共识、讨论实录与手动召开。
- `frontend-app/src/pages/ManualTrade.tsx` — 交易台、模拟账户、模式切换、手动交易与信号审批。
- `frontend-app/src/services/` — api/ws/ai/auto/agents/manual/gateway/quotes/strategyManager/strategyHunter 客户端模块，各自封装请求与来源标记。
- `frontend-app/src/chart/indicators.ts` — 前端指标计算，对齐后端结果设计/待验。
- `frontend-app/src/chart/overlays.ts` — 指标线、买卖箭头与 SL/TP 叠加。
- `frontend-app/src/chart/IndicatorStudio.tsx` — 图表侧指标工作室组件。
- `frontend-app/src/components/IndicatorStudio.tsx` — 组件目录中的另一工作室实现，实际引用须以页面 import 为准。
- `frontend-app/src/components/StrategyManagerPanel.tsx` — 策略总管成绩单和建议；页面挂载设计/待验。
- `frontend-app/src/components/StrategyHunterPanel.tsx` — 策略候选流水线；页面挂载设计/待验。
- `frontend-app/src/fx/FutureFx.tsx` — 极光、跑马灯与统计视觉组件。
- `frontend-app/src/pwa/` — 安装引导与 Service Worker 注册支持。
- `frontend-app/src/sw-register.ts` — 独立 Service Worker 注册模块，生效入口以 import 为准。
- `frontend-app/src/styles.css` — 基础样式。
- `frontend-app/src/theme-gold.css` — 暖墨古董金主题。
- `frontend-app/src/theme-future.css` — 前沿视觉叠加主题。
- `frontend-app/public/` — PWA manifest、Service Worker 和图标静态资源。
- `tests/` — 策略、风控、回测、网关、指标、AI 测试及无 pytest 备用运行器。
- `backend/app/backtest/tests/` — 回测契约测试。
- `scripts/dev.sh` — 编译/测试/可选回测检查脚本，只打印服务启动指引。
- `deploy/` — 容器部署文件与 Windows 网关启动支持，生产运行设计/待验。
- `tools/contract_probe.py` — 接口契约探测支持，不能代替真实成交验收。
- `user-strategies/originals/` — 候选原始资料/规格归档，不是自动执行目录。
- `codex-stage/` — position_sizing/notify/journal 及候选策略暂存目录，不代表已注册或启用。
- `reports/` — 已有回测报告目录，不代表当前纸盘或实盘成绩。
- `docs/` — 部署、架构与运行操作文档。

## AI 全自动循环数据流

目标（任务 67/72）：闭合K线 → 标准信号 → AI 研判（analyst/council）→ AI 门 → 新闻过滤 → 风控 → 默认模拟执行 → 编排管仓 → 通知/成交日志/审计。

源码 `ai_auto_loop.py` 的每信号实际顺序为：信号/去重 → **新闻过滤先行** → AI/议会 → AI 门 → 交易模式 → 风控 → 执行；持仓管理另走 orchestrator。`AiAutoConfig` 默认 `ai_stage=analyst`、`gate_mode=confirm`、`max_orders_per_bar=1`、`live_gate_open=False`。闭环由已闭合K线输入驱动；仅点启动不保证有人持续喂数据。

1. 输入 OHLC 窗口及可选 bid/ask；按品种、时间周期处理闭合K线，按 Magic 隔离并检查已有持仓。
2. 策略/指标生成标准信号，携带方向、入场、SL/TP、置信度、理由和 RR。
3. 新闻窗口拦截；构造行情、指标、账户与持仓上下文，AI 在闭合K线/信号事件上分析，避免逐 Tick 请求。
4. analyst 确认门可否决回避/反向判断；council 使用讨论实录、共识与否决决策。AI 不可直接调用无风控的发单通道。
5. auto 直接进入风控；semi 入待确认队列，批准时再次过手动交易风控；manual 只提示。
6. 风控批准后交执行器；默认 PaperAccount；实盘需独立注入并核验真实网关与全部开闸条件（设计/待验）。
7. 更新账户/仓位、执行保本/跟踪/分批止盈等动作，记录每阶段放行、拦截和失败原因。

`feed_routes.py` 提供回放 sink 注入，缺 sink 时 `wired=false`。feed→AiAutoLoop、API 单例→纸账户、网关→后端、持仓管理动作→真实成交的完整共享状态链路均须专项验证。

## 智能体议会设计

基础六席：分析师、策略师、新闻官、风控官、执行官、总指挥。扩展五席：宏观经济、技术结构（SMC）、市场情绪、波动率、时段流动性。支持五席：数据质检、持仓管理、组合相关性、复盘学习、策略挖掘，共 16 个角色；支持组不参与投票，总指挥默认权重 0、负责裁决。

每角色有专属提示词，可通过 `AGENT_PROVIDER_<ROLE>` 绑定供应商、`AGENT_WEIGHT_<ROLE>` 调权，调用有超时/预算，输出结构化意见与讨论实录。源码加权按权重×置信度计入多/空/观望；仅风控官的 veto 是硬否决，其他角色 veto 按观望计票。风控否决或规则新闻禁开单直接 skip，总指挥不能覆盖；总指挥缺席有确定性裁决。数据质检是会前闸门。

任务板要求“AI 不可用则议会弃权、规则路径继续”；源码全员弃权返回 `action=skip/decided_by=abstain_all`，而闭环议会分支按裁决是否匹配信号方向放行，**不能据此承诺弃权一定回退规则路径（设计/待验）**。analyst 的无分析降级行为另见安全模型。

策略总管独立负责成绩单与生命周期：纸交易硬规则可自动暂停并审计通知，软信号只建议；上新/退役由用户决定。策略猎手只处理公开/开源授权资料、保留出处，用自家回测与优化形成建议。冻结令有效：生成文本、猎手入库、候选文件都不等于允许自动注册新策略。

## 安全模型与待验边界

- 默认 PAPER/DRY_RUN。规格实盘门为 `GOLDQUANT_LIVE=1` 加 App 配置总开关；当前网关还要求 `GOLDQUANT_MASTER_LIVE_ENABLED=1`、`GOLDQUANT_DRY_RUN=0`。App 开关跨进程同步与 AI 真实执行器接线为设计/待验；`/health` 的 mode 只反映环境门，不能证明可交易。
- 每单必须硬 SL；默认 0.01 手、硬上限 0.03；默认日亏损熔断 3%、并发仓位 3、总手数 0.03、最大点差 350 points。以实际 RiskConfig 和券商品种 point 核验，点差按 `(ask-bid)/point`，不是价格差直接当点数。
- 风控与执行器应双重校验，按 Magic 管理本系统仓位。panic/停止/平仓是不同动作，断线时不能把请求成功或平仓计划当券商已成交。
- AI 是建议/可选否决门。源码 `ai_gate(confirm)` 在无分析时仍放行，异常亦有降级；新闻不可用/异常有放行分支，风控缺失有仅检查 SL 的降级分支。**这些降级路径未满足“所有订单必过完整风控”的实盘验收要求，设计/待验；发现时停开新仓。**
- MT5 自动连接凭证及 AI key 只从环境读取；任务 60 的交互登录密码只在内存、不落盘/日志，前端提交后清空。不可将密码写入状态文件、报告或审计自由文本。
- 生成策略文本永不 exec；不导入、不启动、不修改 `~/workspace/mt5-trader`，仅可只读引用行情 CSV。
- 路由鉴权、TLS、跨进程状态一致性、重启后熔断保持、真实新闻时效、实时行情新鲜度与实盘恢复均为设计/待验，不能以 UI 可见或 MOCK 状态替代验收。

## 状态与文件

| 文件/状态 | 源码约定与运维含义 |
| --- | --- |
| `backend/data/paper_state.json` | PaperAccount 默认持久化；`GOLDQUANT_PAPER_STATE` 可覆盖，含虚拟账户/仓位等；原子替换写。文件存在、写入成功及恢复连续性须核对。损坏读取可回到初始状态，不能直接视为账户清零。 |
| `backend/data/strategy_manager_state.json` | 总管生命周期状态，`GOLDQUANT_SM_STATE` 可覆盖；自动暂停接入执行层设计/待验。 |
| `backend/data/strategy_candidates.json` | 猎手候选流水线，构造参数可覆盖路径。 |
| `user-strategies/originals/*.spec.json` | 猎手入库规格归档；来源与授权应随候选保留。 |
| `GOLDQUANT_AUDIT_LOG` 指定 JSONL | 审计显式文件输出；未设置且未接 Store 时为有界内存记录，不保证落盘。`audit_log.jsonl` 是备份约定名，不是默认自动创建保证。 |
| SQLite Store | 默认 `:memory:`，持久库路径由实例化指定；表含用户、账户、策略、信号、订单、成交、审计。PostgreSQL 是设计/待验。 |
| `reports/.../report.json`、`report.md` | demo_backtest 的指定输出目录；保留数据路径/区间/行数/校验与指标，不作实时账户依据。 |
| 成交日志输出目录 | trade_journal 按调用导出 UTC 日期报告及 `summary.json`；默认自动定时落盘设计/待验。 |
| 备份目录/`manifest.json` | backup 模块白名单处理 paper_state、策略总管、候选及可选审计；自动备份调度设计/待验。 |
| `GOLDQUANT_STOP_FILE` / `GOLDQUANT_PANIC_FILE` | 网关按配置路径检查控制文件；分别停止或紧急处理后停止，非持仓事实。 |
| 进程内状态 | 交易模式、待确认队列、AI 缓存/议会实录、闭环计数与最近决策、风控状态不应假设全部跨重启恢复；多 worker/多进程一致性设计/待验。 |

## API surface

下表为源码声明的无前缀路径；`main.py` 未统一添加 `/api`。前端默认 `/api` 与代理是否去前缀必须核验，404 不等于空账户。标“接线设计/待验”的路由模块尚未由当前主应用挂载；所有运行响应仍以实际 `/openapi.json` 与来源标签确认。

| 方法 | 路径 | 模块/用途 | 主应用状态（静态） |
| --- | --- | --- | --- |
| GET | `/health` | main 存活、环境门 | 已声明；不是交易就绪证明 |
| GET | `/health/ready`, `/health/version` | health_routes 就绪/版本 | 接线设计/待验 |
| GET | `/strategies`, `/strategies/{strategy_key}` | routes 注册表 | 挂载逻辑可见 |
| POST | `/backtest/run`, `/mining/top10` | routes 回测/寻优 | 挂载逻辑可见 |
| GET; POST/PUT | `/risk/config` | routes 读/写风控 | 挂载逻辑可见 |
| GET | `/account`, `/positions` | routes 账户/持仓 | 挂载逻辑可见；真实网关注入待验 |
| POST | `/panic` | routes 紧急处理 | 挂载逻辑可见；真实平仓回报待验 |
| POST; GET | `/auto-trader/start`, `/auto-trader/pause`; `/auto-trader/status` | routes 规则引擎控制 | 挂载逻辑可见；与独立网关同步待验 |
| GET; POST | `/signals` | signal_routes 查询/计算 | 可选挂载逻辑可见 |
| GET | `/indicators`, `/indicators/combos` | indicator_routes 目录 | 可选挂载逻辑可见 |
| POST | `/indicators/series`, `/indicators/combo-signals` | indicator_routes 计算 | 可选挂载逻辑可见 |
| GET | `/ai/providers`, `/ai/latest`, `/ai/gate` | ai_routes 状态/分析/门 | 可选挂载逻辑可见 |
| POST | `/ai/analyze`, `/ai/test`, `/ai/gate` | ai_routes 分析/手动自检/设置 | 可选挂载逻辑可见 |
| GET; POST | `/gateway/status`; `/gateway/login`, `/gateway/logout`, `/gateway/reconnect` | gateway_routes 登录与连接 | 路由挂载逻辑可见；客户端加载待验 |
| POST; GET | `/auto/start`, `/auto/stop`, `/auto/bar`; `/auto/status`, `/auto/decisions` | auto_routes AI 闭环 | 接线设计/待验 |
| GET; POST | `/agents`, `/agents/support`, `/agents/last`; `/agents/discuss` | agent_routes 名册/实录/讨论 | 接线设计/待验 |
| GET; POST | `/paper/account`, `/paper/positions`; `/paper/reset`, `/paper/price` | paper_routes 模拟盘 | 接线设计/待验 |
| POST | `/manual/order`, `/manual/close`, `/manual/close-all`, `/manual/modify` | manual_routes 开平改单 | 接线设计/待验 |
| GET; POST | `/manual/pending`; `/manual/pending/{pending_id}/approve`, `/manual/pending/{pending_id}/reject` | manual_routes 队列审批 | 接线设计/待验 |
| GET/POST | `/manual/mode` | manual_routes 三模式 | 接线设计/待验 |
| GET; POST | `/feed/status`; `/feed/replay/start`, `/feed/replay/stop` | feed_routes 历史回放 | 接线及 sink 注入设计/待验 |
| GET; POST | `/strategy-manager/status`, `/strategy-manager/recommendations`; `/strategy-manager/review`, `/strategy-manager/set-state` | strategy_manager_routes 生命周期 | 接线设计/待验 |
| GET/POST; POST | `/strategy-hunter/candidates`; `/strategy-hunter/fetch` | strategy_hunter_routes 候选/抓取 | 接线设计/待验 |
| POST | `/strategy-hunter/{id}/extract-spec`, `/queue-intake`, `/record-backtest`, `/record-optimization`, `/recommend`（后四项同一 `{id}` 前缀） | strategy_hunter_routes 候选流水线 | 接线设计/待验 |
| WS | `/ws/xauusd` | main 行情流 | 当前 stub 演示，真实接入设计/待验 |

具体运行、验收与故障处置见 [OPERATIONS.md](OPERATIONS.md)。
