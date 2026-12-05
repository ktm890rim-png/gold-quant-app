# MT5 Gateway — 全自动交易网关

`mt5-gateway/` 是 gold-quant-app 与 MetaTrader 5 终端之间的桥梁。它跑在
**装有 MT5 的 Windows VPS** 上，负责连接终端、推进行情，并驱动后端的
全自动交易引擎（`AutoTrader`）持续自动交易——人工只负责启动、巡检和
紧急停止，循环内部没有任何手动步骤。

> ⚠️ **默认 DRY_RUN（模拟/纸面）**。不显式打开实盘开关，网关绝不会向
> 真实账户发送任何订单。实盘条件见下方「实盘开启清单」，三项缺一不可。

---

## 文件说明

| 文件 | 职责 |
|---|---|
| `run_gateway.py` | **全自动主循环入口**：连接 → 推进行情 → 驱动 AutoTrader → 心跳/重连 → 优雅停止 |
| `mt5_connector.py` | MT5 初始化 / 重连 / 心跳，账户与持仓同步；无 MetaTrader5 包或无终端时优雅降级为桩 |
| `order_executor.py` | 下单执行：点差保护、硬止损强制、手数上限、Magic 隔离、DRY_RUN 拦截 |
| `tick_streamer.py` | Tick / K线轮询推送（回调/生成器，WebSocket-ready）；无 MT5 时桩安全 |

注意：文件夹名带连字符（`mt5-gateway`），**不是** Python 包。网关内部
通过文件路径加载同目录模块；测试同样用 `importlib` 按文件加载，不要用
包导入的方式引它。

---

## 主循环做什么（run_gateway.py）

```text
启动
  └─ 读取环境变量 → 构建 RiskManager / 策略注册表 / AutoTrader / 执行器
  └─ 连接 MT5（失败指数退避重连，5s → 60s 封顶）
主循环（每 GOLDQUANT_POLL_SECONDS 秒，默认 1s）
  ├─ 外部控制检查：STOP 文件 / PANIC 文件 / 风控 panic / 总开关关闭 → 优雅停止
  ├─ 心跳（默认 30s）：失败 → 断开并重连
  ├─ 账户同步（默认 5s）：净值 → RiskManager（新交易日 start_day、
  │    每轮 update_equity，日亏损 3% 熔断在此生效）
  ├─ Tick 级持仓管理：AutoTrader.manage_positions(tick, positions)
  │    → 各策略 on_tick 的移动止损 / 保本动作转发执行器
  └─ 新闭合 K 线检测（最后一根为未闭合，只喂闭合线）：
       AutoTrader.on_closed_bar(df, open_positions)
         → 每个启用策略 generate_signals(全量 df)，只看最后一根信号
         → 同策略同品种已有持仓（Magic）→ 跳过，不重复开仓
         → RiskManager.check_order 过检（无硬止损直接拒）
         → GoldOrderExecutor.send_market_order(action, lot, sl, tp, magic)
停止
  └─ Ctrl+C / SIGTERM / STOP 文件 / panic / 总开关关闭
       → 暂停调度器 → 断开 MT5 → 打印运行统计后干净退出
```

K线 DataFrame 列固定为：`time, open, high, low, close, volume`。

无 MT5 终端的机器上（例如开发机）：网关不崩溃，进入 **idle DRY_RUN
模式**——只打日志和心跳、绝不交易，补上终端后重启即可。

---

## 安全规则（已编码，改代码也不许绕过）

1. **默认 DRY_RUN**：`GOLDQUANT_LIVE`、`GOLDQUANT_MASTER_LIVE_ENABLED`、
   `GOLDQUANT_DRY_RUN=0` 三者同时满足才可能实盘；执行器自身还会再查
   一遍 `GOLDQUANT_LIVE=1` **及总开关**；开仓、改单、平仓和每次成交模式重试均检查。
2. **每笔开仓必须有硬止损**：无 SL / SL=0 / NaN / Infinity 在执行器拒绝。
   平仓必须绑定现有持仓 ticket，并核对品种、Magic、方向和数量，不能借平仓接口开新仓。
3. **手数上限**：默认 0.01 手，单笔硬上限 0.03 手，总持仓 ≤ 0.03 手、
   最多 3 个持仓，超限拒绝。
4. **日亏损熔断**：当日亏损达日初净值的 3%（可配）→ `RiskManager`
   熔断，当日不再开新单；另有回撤、连亏、单笔风险熔断。
5. **点差保护**：点差 > 350 点（可配）拒单。
6. **凭证只走环境变量**：代码和日志里永远不出现 MT5 密码；本目录任何
   文件都不许写真实账号密码。
7. **绝不导入/启动 `~/workspace/mt5-trader`**：那是只读参考与数据源，
   本项目不修改、不复用它的实盘程序。

### 网关修复验收与连接行为

- 执行器硬上限固定为 0.03，构造参数只能收紧，不能放大；实盘报价和品种 point
  不可用时拒单。无终端的 DRY_RUN 允许仅校验请求并返回明确标注的模拟结果。
- 实盘开仓要求终端账户报告 hedging 模式；netting/exchange 模式会合并同品种持仓，
  不能靠 Magic 隔离，因此拒绝开仓。已有持仓的核验平仓仍可执行。
- `order_send` 只在券商明确返回 `INVALID_FILL` 时切换成交模式；异常或丢失响应
  不重发，以免重复成交。此时须先核对终端成交记录。
- 连接时校验实际登录的账号/服务器；登录失败或异常不会退回终端缓存账号。
  心跳以 `terminal_info.connected` 为准，缓存账户信息不能覆盖断线状态。
- Connector 重连采用有次数上限的指数退避；Runner 默认心跳间隔 30 秒，失败后
  断开并重连（5 秒起、60 秒封顶）。`--once` 最多尝试两次；无 MT5 包时立即
  进入 idle，不反复等待。已安装包但暂时连接失败的 idle 状态会按心跳周期再尝试。
- Streamer 默认始终选合成行情；显式 `dry_run=False` 才选 MT5 只读行情源。
  Runner 不允许合成数据驱动实盘开仓。有限回放结束后 WebSocket 事件生成器正常退出。

离线安全回归（全部使用内存假终端，不发真实订单）：

```bash
python3 mt5-gateway/test_gateway_safety.py
python3 -m py_compile mt5-gateway/mt5_connector.py mt5-gateway/order_executor.py mt5-gateway/run_gateway.py mt5-gateway/tick_streamer.py mt5-gateway/test_gateway_safety.py
python3 tests/run_tests.py
```

现有 `tests/test_gateway.py` 有一项旧用例仅开启 `GOLDQUANT_LIVE=1` 就要求
假券商成交，与必须开启总开关的新契约冲突。本任务不修改该目录；可显式为假券商
测试开启总开关运行旧测试：`GOLDQUANT_MASTER_LIVE_ENABLED=1 python3 tests/run_tests.py`。
新回归另外验证总开关关闭和成交模式重试期间撤销总开关均拒绝真实发送。

---

## Windows VPS 运行步骤

### 1. 准备 VPS

- Windows Server / Windows 10+ VPS，内存 ≥ 2 GB，能 7×24 开机。
- 安装 **MetaTrader 5 终端**（券商官网版），登录你的 MT5 账户，
  打开 XAUUSD 图表，确认行情在跳动、左下角连接正常。
- MT5 里开启算法交易：菜单 `工具 → 选项 → EA交易`，勾选
  「允许算法交易」等相应选项（网关经 Python API 下单，不需要往
  图表上挂 EA）。
- 安装 **Python 3.11+**（勾选 Add to PATH），然后在 PowerShell 里：

```powershell
pip install MetaTrader5 pandas numpy
```

> MetaTrader5 的 Python 包只有 Windows 版。网关必须和 MT5 终端跑在
> **同一台机器**上。后端（FastAPI）可以跑在别处，但网关不行。

### 2. 放代码

把整个 `gold-quant-app` 目录拷到 VPS，例如 `C:\gold-quant-app\`
（保持 `backend\` 与 `mt5-gateway\` 的相对位置不变，网关靠相对路径
找后端的策略/风控/AutoTrader）。

### 3. 设环境变量（PowerShell，当前会话）

```powershell
cd C:\gold-quant-app\mt5-gateway

# --- 先 DRY_RUN 跑通（什么都不要改）---
$env:GOLDQUANT_LIVE = "0"
$env:GOLDQUANT_MASTER_LIVE_ENABLED = "0"
$env:GOLDQUANT_DRY_RUN = "1"

# --- MT5 连接（只填你自己的，密码只放环境变量，不要写进任何文件）---
$env:GOLDQUANT_MT5_SERVER = "你的券商服务器名"
$env:GOLDQUANT_MT5_LOGIN = "你的MT5账号"
$env:GOLDQUANT_MT5_PASSWORD = "你的MT5密码"
$env:GOLDQUANT_MT5_TERMINAL_PATH = "C:\Program Files\MetaTrader 5\terminal64.exe"

# --- 品种 / 周期 / 手数 ---
$env:GOLDQUANT_SYMBOL = "XAUUSD"
$env:GOLDQUANT_TIMEFRAME = "M5"
$env:GOLDQUANT_DEFAULT_LOT = "0.01"
```

长期运行时建议用 `setx` 写成用户级环境变量，或用启动脚本统一设置；
**不要**把填好密码的脚本提交到 git / 发到聊天里。

### 4. 启动（DRY_RUN 先行）

```powershell
python run_gateway.py            # 持续运行的自动循环
python run_gateway.py --once     # 只跑一轮轮询就退出（冒烟检查）
```

DRY_RUN 下日志会打出每笔「本应下单」的动作和被风控拒绝的原因。
至少观察一个完整交易日：信号、止损价、手数、Magic 都对，熔断和
持仓同步都正常，再考虑下一步。

可选参数：`--symbol`、`--timeframe`、`--bars`（默认 300）、
`--poll-seconds`（默认 1.0）。

### 5. 停止 / 紧急停止

| 方式 | 效果 |
|---|---|
| `Ctrl+C` | 优雅停止：暂停调度、断开连接、打印统计 |
| 新建 STOP 文件（`GOLDQUANT_STOP_FILE` 指向的路径） | 同上，适合脚本/远程触发 |
| 新建 PANIC 文件（`GOLDQUANT_PANIC_FILE` 指向的路径） | **紧急**：生成全部平仓计划并停止循环 |
| 后端 App 的 panic / 紧急平仓按钮 | 经风控 panic 通道熔断，网关检测到后停止 |

示例（另开一个 PowerShell 窗口）：

```powershell
$env:GOLDQUANT_STOP_FILE = "C:\gold-quant-app\STOP"
New-Item C:\gold-quant-app\STOP   # 网关下一轮轮询即优雅停止
Remove-Item C:\gold-quant-app\STOP  # 下次启动前记得删掉
```

---

## 实盘开启清单（全部满足才行）

1. DRY_RUN 已连续跑通至少一个交易日，日志无异常下单意图。
2. MT5 终端登录的是**你确认过的实盘账户**（账号、服务器再核一遍）。
3. 三项环境变量同时设置：

```powershell
$env:GOLDQUANT_LIVE = "1"
$env:GOLDQUANT_MASTER_LIVE_ENABLED = "1"   # App 内总开关
$env:GOLDQUANT_DRY_RUN = "0"
```

4. 启动日志出现 `mode: LIVE` 的红色警告行——没看到这行，就是没进
   实盘（仍是 DRY_RUN），不要以为已经在实盘跑。
5. 手数保持 0.01 起步；风控参数（日亏 3%、点差 350、持仓 ≤3）不放宽。

任一项不满足，执行器都会拒绝真实发送并在日志里写明原因。

---

## 环境变量速查

| 变量 | 默认 | 说明 |
|---|---|---|
| `GOLDQUANT_LIVE` | `0` | 实盘总闸之一，必须为 `1` 才可能实盘 |
| `GOLDQUANT_MASTER_LIVE_ENABLED` | `0` | App 内总开关，必须为 `1` |
| `GOLDQUANT_DRY_RUN` | `1` | 实盘时必须显式设为 `0` |
| `GOLDQUANT_MT5_SERVER` / `_LOGIN` / `_PASSWORD` | 空 | MT5 连接信息，仅环境变量 |
| `GOLDQUANT_MT5_TERMINAL_PATH` | 空 | terminal64.exe 路径（可选） |
| `GOLDQUANT_SYMBOL` / `GOLDQUANT_TIMEFRAME` | `XAUUSD` / `M5` | 交易品种与周期 |
| `GOLDQUANT_STRATEGIES` | 空=全部 | 逗号分隔的启用策略 key，如 `ema_atr_trend,orb_breakout` |
| `GOLDQUANT_DEFAULT_LOT` | `0.01` | 默认手数（硬上限 0.03） |
| `GOLDQUANT_DAILY_LOSS_LIMIT_PCT` | `3.0` | 日亏损熔断 % |
| `GOLDQUANT_MAX_POSITIONS` / `GOLDQUANT_MAX_TOTAL_LOT` | `3` / `0.03` | 持仓数/总手数上限 |
| `GOLDQUANT_MAX_SPREAD_POINTS` | `350` | 点差上限（点） |
| `GOLDQUANT_BARS` | `300` | 工作 K 线根数 |
| `GOLDQUANT_POLL_SECONDS` | `1.0` | 主循环轮询间隔 |
| `GOLDQUANT_HEARTBEAT_SECONDS` | `30` | 心跳间隔 |
| `GOLDQUANT_SYNC_SECONDS` | `5` | 账户/持仓同步间隔 |
| `GOLDQUANT_STOP_FILE` / `GOLDQUANT_PANIC_FILE` | 空 | 停止/紧急文件路径 |
| `GOLDQUANT_LOG_LEVEL` | `INFO` | 日志级别 |

策略与 Magic 对照（注册表 `backend/app/strategies/registry.py`）：
ORB 突破 51001、EMA+ATR 趋势 51002、布林回归 51003、时段突破 51004、
ATR 移动止损 51005。每个策略只管自己 Magic 的持仓，互不干扰。

---

## 故障排查

| 现象 | 排查 |
|---|---|
| 日志 `no MT5 terminal available — idle DRY_RUN` | MetaTrader5 包没装 / 终端没开 / 没登录；装好并登录后重启网关 |
| 一直 `connect failed — retrying` | 查服务器名、终端路径、网络；确认 MT5 本身能连上行情 |
| 订单全被拒，原因 `missing hard stop-loss` | 正常保护：策略没给出 SL 的信号不下单，不要绕过 |
| 订单被拒 `spread ... > max` | 点差过大（数据/开盘时段常见），等点差恢复即可 |
| `risk manager HALTED: daily loss ...` | 日熔断已触发，当日停开新单；次日以新净值自动重新锚定 |
| 改了环境变量不生效 | 环境变量只在进程启动时读取，改完必须重启网关 |
| 想立刻全停 | 建 PANIC 文件或用 App 紧急平仓；再到 MT5 终端里人工确认持仓已平 |
