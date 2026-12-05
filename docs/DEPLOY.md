# Gold Quant App 部署文档

> 黄金量化自动交易系统（XAUUSD / MT5）生产部署手册
> 默认 **模拟盘 / DRY_RUN**，实盘必须走文末「上线清单」逐步开启，任何一步没确认都不许开实盘。

---

## 目录

1. [架构总览](#1-架构总览)
2. [Windows VPS：MT5 终端 + 网关](#2-windows-vpsmt5-终端--网关)
3. [后端上服务器：uvicorn + 反向代理](#3-后端上服务器uvicorn--反向代理)
4. [前端构建 + HTTPS + iPhone 添加到主屏幕](#4-前端构建--https--iphone-添加到主屏幕)
5. [上线清单：先模拟，后实盘](#5-上线清单先模拟后实盘)
6. [日常运维与故障排查](#6-日常运维与故障排查)
7. [安全红线（全文有效）](#7-安全红线全文有效)

---

## 1. 架构总览

```
┌──────────────┐   HTTPS/WSS    ┌──────────────────┐
│ iPhone / 浏览器 │ ────────────▶ │  反向代理 (Caddy/  │
│  PWA 主屏幕应用  │               │  Nginx) :443      │
└──────────────┘               └───────┬──────────┘
                                       │
                        ┌──────────────┴──────────────┐
                        ▼                             ▼
                 前端静态文件 dist/            后端 FastAPI
                 (frontend-app)          uvicorn :8000 (仅本机)
                                                      │
                                                      │ 本机调用
                                                      ▼
                                          mt5-gateway 网关进程
                                          run_gateway.py
                                                      │
                                                      ▼
                                          MT5 终端 (Windows)
                                          XAUUSD 行情 / 下单
```

| 组件 | 路径 | 作用 |
|------|------|------|
| MT5 网关 | `mt5-gateway/` | 连 MT5 终端、推行情、执行下单；`order_executor.py` 做点差/止损/手数硬校验 |
| 后端 | `backend/app/` | FastAPI 接口、策略、回测、风控（`core/risk_manager.py`）、自动交易引擎（`core/auto_trader.py`） |
| 前端 | `frontend-app/` | React + TypeScript PWA；只通过 `src/services/api.ts` / `ws.ts` 调后端 |
| 策略 | `backend/app/strategies/registry.py` | `STRATEGIES` 注册表，Magic 从 `51001` 起唯一编号 |

**部署形态选择：**

- **推荐：一台 Windows VPS 全装**（MT5 只能跑 Windows，网关必须与终端同机；后端+前端同机最简单，延迟最低）。
- 也可拆分：Windows VPS 只跑 MT5 + 网关，Linux 服务器跑后端+前端——此时网关与后端之间必须走内网/VPN（如 Tailscale），**绝不把网关端口裸露公网**。

下文按「一台 Windows VPS 全装」写，拆分部署时把第 3、4 节搬到 Linux 机即可，命令基本一致。

---

## 2. Windows VPS：MT5 终端 + 网关

### 2.1 VPS 选型最低要求

| 项 | 最低 | 推荐 |
|----|------|------|
| 系统 | Windows Server 2019 | Windows Server 2022 |
| CPU / 内存 | 2 核 / 4 GB | 4 核 / 8 GB |
| 硬盘 | 40 GB SSD | 80 GB SSD |
| 网络 | 能直连券商服务器、延迟低 | 机房靠近券商服务器（伦敦/纽约优先） |
| 时区 | 统一设为 UTC 或与券商平台时间对齐，并在运维记录里写明 | 同左 |

> 注意：MT5 终端需要图形桌面常驻登录。VPS 重启后要设置自动登录并自启终端（见 2.6），否则终端没起来，网关连不上。

### 2.2 安装 MT5 终端

1. 从**你券商官网**下载 MT5 安装包（不要用第三方下载站的包）。
2. 双击安装，路径保持默认（`C:\Program Files\MetaTrader 5\`）。
3. 打开 MT5 → `文件 → 登录到交易账户`，输入券商给的账号、密码、服务器名登录。
   - **密码只在终端里输，不要写进任何代码/文档/聊天。**
4. 在「市场报价」里右键 → 显示全部，找到 `XAUUSD` 并双击打开图表，确认行情在跳动、点差正常。
5. `工具 → 选项 → EA交易`：勾选「允许算法交易」；主界面顶部「自动交易」按钮保持开启（网关下单依赖它）。
6. 先用**模拟账户**登录完成全部部署和联调；实盘账户等第 5 节清单走完再换。

### 2.3 安装 Python

1. 从 python.org 下载 Python 3.11+（64 位）安装包。
2. 安装时勾选 **Add python.exe to PATH**。
3. 开 PowerShell 验证：

```powershell
python --version
pip --version
```

4. 拉取项目代码到固定目录，例如 `C:\gold-quant-app`：

```powershell
cd C:\
git clone <你的仓库地址> gold-quant-app
cd gold-quant-app
```

5. 建虚拟环境并装依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
pip install MetaTrader5
```

> `MetaTrader5` 官方包**只有 Windows 版**，所以网关只能在 Windows 上真连终端；在 Linux/Mac 上导入网关模块会走保护分支（stub 模式，不报错、但不下真单）。这是设计如此，不是装坏了。

### 2.4 环境变量（凭证只走环境变量）

在 VPS 上建 `C:\gold-quant-app\.env`（已在 `.gitignore` 里，**绝不提交 git、绝不发聊天**），或用系统环境变量。模板见项目根目录 `.env.example`。

| 变量 | 示例 | 说明 |
|------|------|------|
| `GOLDQUANT_LIVE` | `0` | **总闸**：`0`=模拟/DRY_RUN（默认）；`1`=允许实盘发送，还须 App 内总开关同时打开 |
| `MT5_LOGIN` | `12345678` | MT5 账号（只存服务器本机） |
| `MT5_PASSWORD` | `********` | MT5 密码（只存服务器本机，不落盘到代码/日志） |
| `MT5_SERVER` | `Broker-Server` | 券商服务器名，与终端登录的一致 |
| `MT5_TERMINAL_PATH` | `C:\Program Files\MetaTrader 5\terminal64.exe` | 终端可执行文件路径 |
| `GOLDQUANT_SYMBOL` | `XAUUSD` | 交易品种，默认 XAUUSD |
| `GOLDQUANT_LOT` | `0.01` | 默认手数；硬上限 0.03，代码层拒绝超限 |
| `GOLDQUANT_MAX_SPREAD_POINTS` | `350` | 最大允许点差（点，point=0.01）；超了拒单 |
| `API_BASE` / 后端地址 | `http://127.0.0.1:8000` | 网关/前端调后端的地址，同机用本机地址 |

PowerShell 临时设置（当前窗口有效）：

```powershell
$env:GOLDQUANT_LIVE = "0"
```

长期生效：`系统属性 → 环境变量` 里添加，或写入 `.env` 由启动脚本加载。**改完环境变量必须重启网关进程才生效。**

### 2.5 启动网关（先 DRY_RUN）

```powershell
cd C:\gold-quant-app
.\.venv\Scripts\Activate.ps1
python mt5-gateway\run_gateway.py
```

启动后应看到：连接 MT5 成功、账户信息同步、心跳正常、行情开始推送。主循环逻辑：

```
连 MT5 → 订阅 XAUUSD Tick/K线 → 新K线闭合 → AutoTrader 跑全部启用策略
→ 只看最后一根K线信号 → 同策略(Magic)同品种已有持仓则跳过
→ RiskManager.check_order 过检 → 执行器下单 → on_tick 管理持仓(移动止损)
```

DRY_RUN 下执行器 `GoldOrderExecutor(dry_run=True)` 只打印/记录「本应下单」的动作，**不向券商发真单**。以下任一情况执行器直接拒单（模拟实盘都一样）：

- `sl` 为空或 0（**没有硬止损不许下单**）；
- 手数 > 0.03；
- 当前点差超过 `max_spread_points`（默认 350 点）；
- `dry_run=True` 或 `GOLDQUANT_LIVE != '1'` 时尝试实盘发送。

### 2.6 让网关常驻（开机自启）

任选一种，**不要**关掉控制台窗口就当它还在跑：

- **任务计划程序**：创建任务 → 触发器「登录时」→ 操作启动 `run_gateway.bat`（脚本里先 `cd` 项目目录、激活 venv、再跑 python），勾选「不管用户是否登录都要运行」需配合自动登录。
- **NSSM**（把 python 注册成 Windows 服务）：

```powershell
nssm install GoldQuantGateway "C:\gold-quant-app\.venv\Scripts\python.exe" "C:\gold-quant-app\mt5-gateway\run_gateway.py"
nssm set GoldQuantGateway AppDirectory C:\gold-quant-app
nssm start GoldQuantGateway
```

MT5 终端同样设开机自启（快捷方式放进 `shell:startup` 文件夹），且**终端要比网关先起来**：网关启动脚本里留 30 秒延时或失败重连（连接器自带重连/心跳）。

---

## 3. 后端上服务器：uvicorn + 反向代理

### 3.1 启动后端

```powershell
cd C:\gold-quant-app\backend
..\.venv\Scripts\Activate.ps1
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

要点：

- **只绑 `127.0.0.1`**，公网流量统一走反向代理（第 3.2 节），不要把 8000 端口直接开到公网。
- `--workers 1`：自动交易状态（风控当日权益、熔断状态）在进程内，多 worker 会状态不一致。扩容靠拆服务，不靠加 worker。
- 健康检查：`curl http://127.0.0.1:8000/health` 返回正常后再配代理。
- 主要接口：`/strategies`、`/backtest/run`、`/risk/config`、账户/持仓接口、紧急平仓接口；实时行情走 WebSocket `/ws/xauusd`。
- 常驻方式同 2.6：NSSM 注册服务 `GoldQuantBackend`，或任务计划程序自启。

Linux 机部署后端时命令一致：`uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1`，常驻用 systemd。

### 3.2 反向代理（HTTPS 在这一层终结）

准备：一个域名（如 `gold.example.com`）解析到 VPS 公网 IP；防火墙只放行 80/443，8000 不对公网开放。

**方案 A：Caddy（推荐，自动签 HTTPS 证书）**

`Caddyfile`：

```caddyfile
gold.example.com {
    # 前端静态文件
    root * C:\gold-quant-app\frontend-app\dist
    file_server
    try_files {path} /index.html

    # 后端 API
    handle /api/* {
        reverse_proxy 127.0.0.1:8000
    }
    # WebSocket 行情
    handle /ws/* {
        reverse_proxy 127.0.0.1:8000
    }
}
```

```powershell
caddy run --config Caddyfile
```

Caddy 会自动申请并续期 Let's Encrypt 证书，无需手动管证书。

**方案 B：Nginx（Windows/Linux 通用）**

```nginx
server {
    listen 80;
    server_name gold.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name gold.example.com;
    ssl_certificate     C:/certs/fullchain.pem;   # 证书路径按实际改
    ssl_certificate_key C:/certs/privkey.pem;

    root C:/gold-quant-app/frontend-app/dist;
    index index.html;

    location / {
        try_files $uri $uri/ /index.html;
    }
    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
    location /ws/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

### 3.3 上线后验证

```powershell
curl https://gold.example.com/health
curl https://gold.example.com/api/strategies
```

浏览器打开 `https://gold.example.com`，确认：页面能开、地址栏有锁、看板数据在刷新（WebSocket 连上）、策略库能列出注册表里的策略。

---

## 4. 前端构建 + HTTPS + iPhone 添加到主屏幕

### 4.1 构建前端

在开发机或服务器上（需要 Node.js 18+）：

```bash
cd frontend-app
npm install
npm run build
```

产物在 `frontend-app/dist/`，把整个 `dist/` 交给第 3.2 节的反向代理托管即可。接口地址走 `src/services/api.ts` 的 `API_BASE`：同域名部署时留相对路径/同源地址，**不要把内网 IP 写死进构建产物**。

注意：`api.ts` 在后端不可达时会回退到明确标注 **MOCK** 的假数据。看到界面上有 MOCK 标记，说明连的是假数据、不是真账户，**绝不能据此判断持仓和盈亏**，先查后端连通性。

### 4.2 为什么必须 HTTPS

本应用是 PWA（可安装到手机主屏幕的应用形态），浏览器有硬性规定：

- **Service Worker、PWA 安装、离线缓存只在 HTTPS（或 localhost）下可用**，纯 HTTP 打开只能当普通网页，装不到主屏幕；
- iOS Safari 同理：没有 HTTPS，「添加到主屏幕」出来的只是一个网页书签图标，没有独立应用体验，且推送/离线能力受限；
- 行情和账户数据走公网传输也必须加密，所以生产环境 **HTTPS 是硬要求，不是可选项**。

自检：手机浏览器打开站点 → 地址栏有锁、无「不安全」提示 → 才进行下一步安装。

### 4.3 Sophia：把应用加到 iPhone 主屏幕（一步步照做）

> 必须用 **Safari** 操作，微信内置浏览器、Chrome 里都没有这个入口。

1. 打开 iPhone 上的 **Safari**。
2. 在地址栏输入部署好的网址（如 `https://gold.example.com`），打开，等页面完全加载出来、地址栏出现小锁图标。
3. 点屏幕**底部中间的「分享」按钮**（一个方框、中间有向上箭头的图标）。如果底部工具栏没显示，先轻点一下地址栏或上下滑动一下页面让它出来。
4. 在弹出的分享菜单里**向上滑动**，找到并点 **「添加到主屏幕」**（图标是一个方框中间带 `+`）。
5. 进入确认页：上方是应用图标和名称（可改成短名字，如「黄金量化」），下方是网址，确认无误后点右上角 **「添加」**。
6. 回到 iPhone 主屏幕，找到刚出现的图标，点开验证：以独立窗口打开（没有 Safari 地址栏）、能看到看板数据刷新，即安装成功。
7. 以后日常使用**只点主屏幕这个图标**进，不要再从微信/短信里的链接打开（那些是内置浏览器，看不到真实安装效果，也容易掉登录态）。

常见问题：

| 现象 | 原因 / 处理 |
|------|------------|
| 分享菜单里没有「添加到主屏幕」 | 不是在 Safari 里打开的（多半是微信里点开的链接）；复制网址到 Safari 重新打开 |
| 加完图标点开还是普通网页样子 | 站点不是 HTTPS 或 PWA 配置没生效；让部署方检查证书与 manifest/Service Worker |
| 图标打开是空白/转圈 | 后端没起来或网络不通；先在 Safari 里直接打开网址看能不能出页面 |
| 数据标着 MOCK | 后端 API 没连上（见 4.1），不是真数据，先修后端再看盘 |

Android（备用）：用 Chrome 打开站点 → 右上角 `⋮` 菜单 →「安装应用 / 添加到主屏幕」→ 确认安装，步骤同理。

---

## 5. 上线清单：先模拟，后实盘

### 阶段一：模拟盘（至少连续跑满 5 个交易日，一项不合格就顺延）

- [ ] MT5 登录的是**模拟账户**，`GOLDQUANT_LIVE` 未设置或为 `0`，执行器 `dry_run=True`
- [ ] 网关连续运行无掉线，心跳/重连日志正常，终端「自动交易」开启
- [ ] 后端 `/health` 正常，前端 HTTPS 可访问，iPhone 主屏幕图标已装好且数据为真实模拟数据（无 MOCK 标记）
- [ ] 每个启用策略都出过信号：信号只在**新K线闭合**时触发、只执行最后一根K线的信号
- [ ] 同策略（同 Magic）同品种已有持仓时不再重复开仓
- [ ] 每笔模拟单都带硬止损和止盈，止损价不为空
- [ ] 手数恒为默认 0.01，从未超过硬上限 0.03
- [ ] 点差过大时（如数据发布时段）出现过拒单记录，点差保护生效
- [ ] 人为把当日亏损推到 3% 附近，验证日亏损熔断：`RiskManager` 置 `halted`、停止新开仓，次日 `start_day` 后恢复
- [ ] 点过一次 App 内「紧急平仓 / panic」：`panic()` 生效，持仓处理符合预期，`reset_panic()` 能恢复
- [ ] 回测报告已看：目标策略在 `backend` 回测引擎（下一根K线开盘成交、盘中先止损后止盈、含点差 0.30 + 滑点 0.05 + 每笔成本 0.36）下 PF、回撤、胜率可接受，且参数寻优建议不是 REJECT
- [ ] 日志、成交记录、净值曲线每天有人看；异常先停、查清再续

### 阶段二：切实盘（逐步开闸，每步做完验证一步）

> 前提：阶段一全部打勾，且由 Sophia 本人明确说「上实盘」。任何人（含自动化脚本）不得跳过本阶段直接改环境变量开实盘。

1. **换账户**：MT5 终端退出模拟账户，登录实盘账户；核对账号、服务器、余额三处无误（密码仍只在终端里输入）。
2. **复核风控参数**（`RiskConfig` 默认值，按需在配置里改小、不许改大红线）：

   | 参数 | 默认 | 说明 |
   |------|------|------|
   | `daily_loss_limit_pct` | 3.0 | 当日亏损达净值 3% 熔断停开 |
   | `max_positions` | 3 | 最大同时持仓数 |
   | `max_total_lot` | 0.03 | 总持仓手数上限 |
   | `default_lot` | 0.01 | 默认下单手数 |
   | `hard_max_lot` | 0.03 | 单笔硬上限，代码层拒绝超限 |
   | `max_spread_points` | 350 | 点差上限（point=0.01），超了拒单 |
3. **只开一个策略试跑**：策略库里只启用 1 个表现最稳的策略，其余全部禁用；手数保持 0.01。
4. **改环境变量**：把服务器上 `GOLDQUANT_LIVE` 改为 `1`。
5. **打开 App 内总开关**：在前端设置页打开实盘总开关（环境变量 + App 开关**双条件**，缺一不可，执行器才会真发单）。
6. **重启网关**并盯第一笔单全程：信号 → 风控过检 → 下单成功 → 终端里核对单号、Magic、手数、止损止盈价全部正确。
7. **小步放量**：首周只跑单策略 0.01 手；无异常一周后，再逐个启用其他策略；手数调整每次只动一档且不越 0.03 硬上限。
8. **随时可退**：任何异常 → App 内关总开关或点紧急平仓 → 再把 `GOLDQUANT_LIVE` 改回 `0` 并重启网关，回到模拟状态排查。

### 安全规则（实盘期间长期有效）

- **每单必带硬止损**：无 SL 的订单在风控层和执行器层双重拒绝，不存在例外通道。
- **手数红线**：默认 0.01，硬上限 0.03；改这个数字要改代码并重新过测试，不许只改配置绕过。
- **熔断不绕过**：日亏损 3% 熔断触发后当天不再开新仓，不许手动 `reset` 强行恢复（`panic` 状态同理，先查原因）。
- **点差保护**：重大数据/开盘跳价时点差放大属正常拒单，不要为了成交去调高 `max_spread_points` 硬闯。
- **手动单互斥**：系统运行期间不要在同一账户手动开 XAUUSD 单；系统的持仓管理（移动止损等）按 Magic 识别自己的单，手动单被误判会互相干扰。手动单系统绝不主动去动，但同账户混跑的风险由操作人自担——推荐实盘账户专户专用。
- **凭证纪律**：MT5 密码、API 密钥只存服务器环境变量/本机安全存储，不进代码、不进 git、不进聊天和文档。
- **不碰旧项目**：`~/workspace/mt5-trader` 只作只读数据参考，本系统不导入、不启动、不修改它里面的任何实盘程序。
- **变更留痕**：改策略参数、改风控、开关实盘，每次都在运维记录里写明时间、改了什么、谁让改的。

---

## 6. 日常运维与故障排查

| 现象 | 先查什么 |
|------|---------|
| 前端打开是 MOCK 数据 | 后端是否在跑（`/health`）、代理 `/api/` 转发、VPS 防火墙 |
| 行情不动 | MT5 终端是否登录且行情在跳、网关心跳日志、WebSocket 连接 |
| 有信号不下单 | 依次查：同 Magic 已有持仓？风控拒单原因（看 `check_order` 返回的 reason）？点差超限？`halted` 熔断中？`GOLDQUANT_LIVE`/App 总开关状态？ |
| 下单被拒「无止损」 | 策略给出的 `sl_price` 为空/0，查策略参数，不要绕过校验 |
| VPS 重启后全停 | 终端自动登录与自启、网关/后端服务自启顺序（终端先、网关后） |
| 证书过期/HTTPS 报错 | Caddy 自动续期一般无感；Nginx 方案手动续证后 reload |
| 当日突然停止开仓 | 大概率日亏损熔断已触发，先看净值和日志确认，再决定次日恢复，不要盘中强开 |

备份：每天收盘后备份 `.env`（加密保存）、后端日志、当日成交记录；代码靠 git，数据 CSV 不进仓库。

---

## 7. 安全红线（全文有效）

1. 默认 DRY_RUN/模拟盘；实盘 = `GOLDQUANT_LIVE=1` **且** App 内总开关打开，缺一不可。
2. 每笔订单必须有硬止损；单笔手数硬上限 0.03，超限代码层拒绝。
3. 日亏损熔断（默认 3%）、最大持仓数、最大总手数、点差过滤必须开启且不许绕过。
4. 凭证只走环境变量，绝不写进代码、文档、聊天记录。
5. 绝不导入/启动/修改 `~/workspace/mt5-trader` 的实盘程序，它只是只读参考。
6. 部署、切实盘、改风控参数等关键动作，执行前由 Sophia 本人确认，执行后留记录。
