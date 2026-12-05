#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
三轮结论汇总 Excel (2026-11-08, user order: package the three reports'
conclusions into one Excel).
Reports: (1) OPT-PRO 健康进场验证 (2) 止损深度解剖 (3) 进场优化验证
         + 最优候选实算 (PRO-DYN+G2 / PRO-EQ+G2 / PRO-EQ).
Sheets: 总览 | PRO核验 | 止损解剖 | 进场优化 | 明细-PRO-DYN+G2 | 明细-PRO-EQ+G2 | 明细-PRO-EQ
All headline numbers are recomputed from the trade CSVs with the same
run_stats() used by the backtest engine; older candidates (Q1/P3/R2/A-C1/A-C2/
TP1) are quoted from their verified reports.
"""
import importlib.util, csv, json
from datetime import datetime, timezone
from copy import copy

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

spec = importlib.util.spec_from_file_location(
    "opt", "/home/hatch/workspace/mt5-trader/research/fixedpro-q1-A-C1-opt-20261108.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

BASE = "/home/hatch/workspace/mt5-trader/research/"
DATA = "/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261108.csv"
OUT = BASE + "fixedpro-q1-三轮结论汇总-20261108.xlsx"


def num(r, k):
    return float(r[k])


def parse_t(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


def risk_of(r):
    e = num(r, "entry_price"); s = num(r, "stop_init")
    return (e - s) if r["direction"] == "long" else (s - e)


def load_csv(p):
    return list(csv.DictReader(open(p)))


def to_trade(r):
    d = {}
    for k, v in r.items():
        if k in ("entry_time", "exit_time"):
            d[k] = parse_t(v)
        elif k in ("box_width", "entry_price", "stop_init", "tp_price", "tp1_price",
                   "gross", "net", "size", "score"):
            d[k] = float(v) if v not in ("", None) else 0.0
        elif k == "bars_held":
            d[k] = int(float(v))
        elif k == "tp1_hit":
            d[k] = (v == "True")
        else:
            d[k] = v
    return d


def stats_of(trades):
    st = m.run_stats("x", trades)
    return {"net": st["net"], "pf": st["pf"], "dd": st["max_dd"],
            "win_rate": st["win_rate"], "is_pf": st["is"]["pf"],
            "oos_pf": st["oos"]["pf"],
            "monthly": {k: round(v, 2) for k, v in sorted(st["monthly"].items())},
            "n": len(trades),
            "tp": sum(1 for t in trades if t["exit_reason"] == "TP"),
            "sl": sum(1 for t in trades if t["exit_reason"] == "SL")}


# ---------- load trade lists ----------
pro_eq = [to_trade(r) for r in load_csv(BASE + "fixedpro-q1-A-C1-opt-pro-pro-eq-trades-20261108.csv")]
pro_dyn = [to_trade(r) for r in load_csv(BASE + "fixedpro-q1-A-C1-opt-pro-pro-dyn-trades-20261108.csv")]
pro_safe = [to_trade(r) for r in load_csv(BASE + "fixedpro-q1-A-C1-opt-pro-pro-safe-trades-20261108.csv")]
pro_g2 = [to_trade(r) for r in load_csv(BASE + "fixedpro-q1-A-C1-opt-entry-pro-g2-trades-20261108.csv")]
g1 = [to_trade(r) for r in load_csv(BASE + "fixedpro-q1-A-C1-opt-entry-g1-trades-20261108.csv")]
opt_eq = [to_trade(r) for r in load_csv(BASE + "fixedpro-q1weak-A-C1-opt-eq-trades-20261108.csv")]
opt_dyn = [to_trade(r) for r in load_csv(BASE + "fixedpro-q1weak-A-C1-opt-dyn-trades-20261108.csv")]

# PRO-DYN + G2: PRO-DYN trades + the same 3 G2 rows rescaled to 1.5x
g2_rows = [t for t in pro_g2 if t.get("mode") == "G2_reentry"]
dyn_g2 = list(pro_dyn)
for t in g2_rows:
    d = dict(t)
    d["gross"] = t["gross"] * 1.5
    d["net"] = t["gross"] * 1.5 - 0.54
    d["size"] = 1.5
    dyn_g2.append(d)
dyn_g2.sort(key=lambda t: int(t["exit_time"]))

S = {name: stats_of(tr) for name, tr in (
    ("PRO-DYN+G2", dyn_g2), ("PRO-EQ+G2", pro_g2), ("PRO-DYN", pro_dyn),
    ("PRO-EQ", pro_eq), ("PRO-SAFE", pro_safe), ("G1", g1),
    ("OPT-DYN", opt_dyn), ("OPT-EQ", opt_eq))}
for k, v in S.items():
    print(f"{k:12s} n={v['n']:3d} TP={v['tp']:3d} SL={v['sl']:3d} net={v['net']:+9.2f} "
          f"PF={v['pf']:.3f} DD={v['dd']:.2f} win={v['win_rate']:.1f}% IS={v['is_pf']:.2f} OOS={v['oos_pf']:.2f}")

# ---------- SL deep-dive recompute (30 bars past exit) ----------
def load_bars(path):
    bars = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row["time"])
            bars.append({"time": int(t.timestamp()), "open": float(row["open"]),
                         "high": float(row["high"]), "low": float(row["low"]),
                         "close": float(row["close"])})
    bars.sort(key=lambda b: b["time"])
    return bars


bars = load_bars(DATA)
idx_of = {b["time"]: i for i, b in enumerate(bars)}


def dissect(trades, window=30):
    out = []
    for r in trades:
        if r["exit_reason"] != "SL":
            continue
        ei = idx_of[int(r["exit_time"])]
        d = 1 if r["direction"] == "long" else -1
        entry = r["entry_price"]; stop = r["stop_init"]; tp = r["tp_price"]
        risk = abs(entry - stop)
        win = bars[ei + 1: ei + 1 + window]
        if not win:
            out.append({**r, "cat": "DEAD", "adv_r": None, "reached_tp": False,
                        "back_entry": False, "wick": False})
            continue
        if d == 1:
            worst = min(b["low"] for b in win)
            adv = (stop - worst) / risk
            reached = any(b["high"] >= tp for b in win)
            back = any(b["high"] >= entry for b in win)
        else:
            worst = max(b["high"] for b in win)
            adv = (worst - stop) / risk
            reached = any(b["low"] <= tp for b in win)
            back = any(b["low"] <= entry for b in win)
        eb = bars[ei]
        wick = (eb["close"] > stop) if d == 1 else (eb["close"] < stop)
        if reached:
            cat = "WOULD_WIN"
        elif adv >= 1.0:
            cat = "NECESSARY"
        elif back:
            cat = "GREY"
        else:
            cat = "DEAD"
        out.append({**r, "cat": cat, "adv_r": round(adv, 2), "reached_tp": reached,
                    "back_entry": back, "wick": wick})
    return out


pro_sl = dissect(pro_eq)
pro_keys = {(t["entry_time"], t["direction"]) for t in pro_eq}
filtered = [t for t in opt_eq if (t["entry_time"], t["direction"]) not in pro_keys]
filt_sl = dissect(filtered)
print(f"PRO-EQ SLs: {len(pro_sl)} (WOULD_WIN {sum(1 for x in pro_sl if x['cat']=='WOULD_WIN')}, "
      f"NECESSARY {sum(1 for x in pro_sl if x['cat']=='NECESSARY')}, "
      f"DEAD {sum(1 for x in pro_sl if x['cat']=='DEAD')}, GREY {sum(1 for x in pro_sl if x['cat']=='GREY')})")
print(f"filtered SLs: {len(filt_sl)} (WOULD_WIN {sum(1 for x in filt_sl if x['cat']=='WOULD_WIN')}, "
      f"NECESSARY {sum(1 for x in filt_sl if x['cat']=='NECESSARY')}, "
      f"DEAD {sum(1 for x in filt_sl if x['cat']=='DEAD')}, GREY {sum(1 for x in filt_sl if x['cat']=='GREY')})")

# ---------- workbook ----------
wb = openpyxl.Workbook()
HDR_FILL = PatternFill("solid", fgColor="1F4E78")
HDR_FONT = Font(bold=True, color="FFFFFF", size=11)
TITLE_FONT = Font(bold=True, size=13)
SUB_FONT = Font(bold=True, size=11)
MONEY = '#,##0.00'
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def sheet(title, headers, widths):
    ws = wb.create_sheet(title) if wb.sheetnames != ["Sheet"] or wb.active.title != "Sheet" else wb.active
    ws.title = title
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=i, value=h)
        c.font = HDR_FONT; c.fill = HDR_FILL; c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    return ws


def put(ws, row, values, fmts=None, bold=False):
    for i, v in enumerate(values, start=1):
        c = ws.cell(row=row, column=i, value=v)
        c.border = BORDER
        c.font = Font(bold=bold, size=11)
        if fmts and fmts.get(i):
            c.number_format = fmts[i]
        if isinstance(v, str) and len(v) > 40:
            c.alignment = Alignment(wrap_text=True, vertical="top")


def dt(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).replace(tzinfo=None)


# ===== Sheet 1: 总览 =====
ws = wb.active
ws.title = "总览"
ws.sheet_properties.pageSetUpPr.fitToPage = True
ws.column_dimensions["A"].width = 22
ws.column_dimensions["B"].width = 13
ws.column_dimensions["C"].width = 11
ws.column_dimensions["D"].width = 11
ws.column_dimensions["E"].width = 9
ws.column_dimensions["F"].width = 9
ws.column_dimensions["G"].width = 9
ws.column_dimensions["H"].width = 11
ws.column_dimensions["I"].width = 11
ws.column_dimensions["J"].width = 46
ws["A1"] = "三轮结论汇总：PRO 健康进场 / 止损解剖 / 进场优化（2026-11-08，数据 XAUUSD M5 2026-05-24～11-06，0.02 手口径，DYN 系 1.5 手动态仓位）"
ws["A1"].font = TITLE_FONT
ws["A2"] = "排行榜（同数据同口径，过线标准 PF≥1.15、笔数≥50、回撤<150U、分月多数正；PRO 系数字全部经引擎重跑核验）"
ws["A2"].font = SUB_FONT
headers = ["候选", "净值(U)", "PF", "回撤(U)", "笔数", "止盈", "止损", "胜率%", "样本内PF", "样本外PF", "备注"]
for i, h in enumerate(headers, start=1):
    c = ws.cell(row=3, column=i, value=h)
    c.font = HDR_FONT; c.fill = HDR_FILL; c.border = BORDER
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
rows_lb = [
    ("PRO-DYN + G2 ★净值/PF最高", S["PRO-DYN+G2"], "G2 三笔复活按原评分 1.5 手；仅影线版 +1569.27U/PF 3.877"),
    ("PRO-DYN", S["PRO-DYN"], "提案表多报 10.58U，实测 +1503.21U"),
    ("PRO-EQ + G2 ★最稳", S["PRO-EQ+G2"], "无杠杆、回撤全场最浅 48.20U"),
    ("PRO-SAFE", S["PRO-SAFE"], "提案表 +1367.42U 复现不了，实测 +1316.73U"),
    ("OPT-DYN", S["OPT-DYN"], "A-C1 + 箱体过滤 + 动态仓位"),
    ("PRO-EQ", S["PRO-EQ"], "提案数字全部一字不差"),
    ("OPT-EQ", S["OPT-EQ"], "A-C1 + 箱体过滤，等手数"),
    ("G1 极窄止损门", S["G1"], "不成立：净亏 -52.10U（误伤 12 笔止盈 +94.50U）"),
    ("TP1 1.0R半仓+尾仓2R", {"net": 911.60, "pf": 2.546, "dd": 53.00, "n": 116, "tp": 79, "sl": 37, "win_rate": 68.1, "is_pf": 2.52, "oos_pf": 2.66}, "出场管理轮唯一折中，止损 46→37 笔，净值 -95.43U"),
    ("A-C2", {"net": 815.63, "pf": 2.201, "dd": 61.76, "n": 108, "tp": 61, "sl": 47, "win_rate": 56.5, "is_pf": 2.10, "oos_pf": 2.65}, "弱月轮盈利最高，过拟合风险最高"),
    ("P3 (SL0.0ATR+TP2R)", {"net": 809.78, "pf": 1.588, "dd": 196.44, "n": 160, "tp": 0, "sl": 0, "win_rate": 0, "is_pf": 0, "oos_pf": 0}, "净值高但回撤超线 46.44U"),
    ("A-C1", {"net": 762.46, "pf": 1.677, "dd": 127.10, "n": 150, "tp": 80, "sl": 70, "win_rate": 53.3, "is_pf": 1.56, "oos_pf": 2.49}, "弱月轮最稳：单条件、邻阈三档全成立"),
    ("R2 (分段TP1 1.5R+尾仓2R)", {"net": 716.98, "pf": 1.579, "dd": 150.91, "n": 160, "tp": 0, "sl": 0, "win_rate": 0, "is_pf": 0, "oos_pf": 0}, "只差回撤 0.91U，带星号备选"),
    ("Q1 (E1+SL0.0ATR+TP1.5R)", {"net": 601.75, "pf": 1.461, "dd": 136.26, "n": 165, "tp": 82, "sl": 83, "win_rate": 49.7, "is_pf": 1.36, "oos_pf": 2.13}, "E1 回撤打磨基线"),
]
r = 4
for name, v, note in rows_lb:
    put(ws, r, [name, v["net"], v["pf"], v["dd"], v["n"], v["tp"], v["sl"],
                v["win_rate"] if v["win_rate"] else "", v["is_pf"] if v["is_pf"] else "",
                v["oos_pf"] if v["oos_pf"] else "", note],
        {2: MONEY, 3: '0.000', 4: MONEY, 8: '0.0', 9: '0.00', 10: '0.00'},
        bold=("★" in name))
    r += 1
r += 1
ws.cell(row=r, column=1, value="三句结论").font = SUB_FONT; r += 1
for line in [
    "1. 最优（净值）：PRO-DYN + G2，+1607.47U / PF 3.947 / 回撤 63.93U；最稳（无杠杆）：PRO-EQ + G2，+1171.02U / PF 3.785 / 回撤 48.20U。",
    "2. 止损解剖：24 笔止损里冤枉 10 笔（41.7%）、必要 9 笔（37.5%）、已死 2 笔、灰色 3 笔；冤枉机会成本 263.95U、必要止损省下 306.50U，基本打平——止损赚的是确定性，不是钱。",
    "3. 进场优化：四方向只 G2（影线猎杀复活）成立 +69.51U；G1 净亏 -52.10U、G3 大败 -372.00U、E2 净 -264.79U，全部作废。",
    "计价口径：0.02 手 = 每点 2U；1.5 手档 = 0.03 手 = 每点 3U；手续费 0.36U/笔（0.02 手），1.5 手档 0.54U/笔。毛利 = 方向×(出场价-入场价)×每点价值。",
    "保留：阈值全在全窗口上挑；样本外仅 17 笔；G2 仅 3 笔样本；DYN 带 1.5 手杠杆（模拟盘口径 0.03 手）。进模拟盘等她点。",
]:
    ws.cell(row=r, column=1, value=line).alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=11)
    r += 1

# ===== Sheet 2: PRO核验 =====
ws2 = sheet("PRO核验", ["变体", "笔数", "止盈", "止损", "止损率%", "净值(U)", "PF", "回撤(U)", "胜率%", "样本内PF", "样本外PF", "提案宣称净值(U)", "核验结论"], [16, 8, 8, 8, 10, 11, 9, 10, 9, 10, 10, 14, 44])
rows2 = [
    ("PRO-EQ", S["PRO-EQ"], 1101.51, "全部一字不差：81 笔、57 TP、24 SL、PF 3.62、DD 48.20U、止损 -420.54U、月度表逐月一致"),
    ("PRO-DYN", S["PRO-DYN"], 1513.79, "表多报 10.58U：表按旧评分（空 85 含 25–35）算，代码按新评分（空 85 只含 30–35）算，5 笔 25–30 空单差额正好 10.58U；月度表也全错；以引擎 +1503.21U 为准"),
    ("PRO-SAFE", S["PRO-SAFE"], 1367.42, "复现不了：新评分 +1316.73U、旧评分 +1327.31U，cap 改 15/20 也对不上（+1359.73/+1473.28）；以引擎 +1316.73U 为准"),
]
r = 2
for name, v, claim, note in rows2:
    put(ws2, r, [name, v["n"], v["tp"], v["sl"], round(100 * v["sl"] / v["n"], 1), v["net"], v["pf"],
                 v["dd"], v["win_rate"], v["is_pf"], v["oos_pf"], claim, note],
        {6: MONEY, 7: '0.000', 8: MONEY, 9: '0.0', 10: '0.00', 11: '0.00', 12: MONEY})
    r += 1
r += 1
ws2.cell(row=r, column=1, value="分月净值（出场时间口径，U）").font = SUB_FONT; r += 1
months = ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
put(ws2, r, ["变体"] + months, bold=True); r += 1
for name in ("PRO-EQ", "PRO-DYN", "PRO-SAFE", "PRO-EQ+G2", "PRO-DYN+G2"):
    put(ws2, r, [name] + [S[name]["monthly"].get(mm, 0.0) for mm in months],
        {i: MONEY for i in range(2, 9)})
    r += 1
r += 1
ws2.cell(row=r, column=1, value="阈值敏感性（PRO-EQ 口径，单阈轮换）").font = SUB_FONT; r += 1
put(ws2, r, ["阈值", "笔数", "净值(U)", "PF", "回撤(U)", "止损笔数", "结论"], bold=True); r += 1
for row in [
    ("long_rbr ≥ 0.15", 90, 1057.59, 3.156, 48.20, 31, "0.20 为峰，邻档只差 44–99U，不算刀锋"),
    ("long_rbr ≥ 0.20 ★", 81, 1101.51, 3.619, 48.20, 24, "峰值"),
    ("long_rbr ≥ 0.25", 75, 1002.56, 3.433, 62.74, 23, "回撤跳升至 62.74U"),
    ("short_bw_min ≥ 25", 87, 1016.43, 2.939, 58.94, 29, "30 为尖峰：25 档少赚 85U"),
    ("short_bw_min ≥ 30 ★", 81, 1101.51, 3.619, 48.20, 24, "峰值"),
    ("short_bw_min ≥ 35", 72, 920.36, 3.656, 52.18, 21, "35 档少赚 181U，尖峰，选值风险记账"),
    ("short_rbr_max ≤ 0.20", 78, 1106.72, 3.723, 48.20, 22, "PF 更高、止损更少"),
    ("short_rbr_max ≤ 0.25", 81, 1101.51, 3.619, 48.20, 24, "提案值，没什么特别"),
    ("short_rbr_max ≤ 0.30", 85, 1137.24, 3.603, 58.94, 25, "净值更高；这条轴基本是平的"),
]:
    put(ws2, r, list(row), {3: MONEY, 4: '0.000', 5: MONEY})
    r += 1
r += 1
ws2.cell(row=r, column=1, value="病灶解剖（事后筛，从 OPT-EQ/DYN 明细亲算，全部与提案一致）：多头 rbr<0.20：18 笔、11 止损（61.1%）、净 -23.35U；空头 bw<30 且 rbr>0.25：19 笔、11 止损（57.9%）、净 -71.13U；DYN 空 85 分档止损 -307.74U 属实。").alignment = Alignment(wrap_text=True, vertical="top")
ws2.merge_cells(start_row=r, start_column=1, end_row=r, end_column=13)

# ===== Sheet 3: 止损解剖 =====
ws3 = sheet("止损解剖", ["类别", "入场时间(UTC)", "方向", "箱体", "风险(点)", "入场价", "止损价", "净亏(U)", "持仓(根)", "出场后30根逆向(R)", "到过TP", "回过入场", "出场根影线"], [13, 16, 8, 8, 10, 11, 11, 10, 9, 15, 8, 8, 10])
r = 2
for x in sorted(pro_sl, key=lambda t: (t["cat"], t["entry_time"])):
    put(ws3, r, [x["cat"], dt(x["entry_time"]), x["direction"], round(x["box_width"], 1),
                 round(abs(x["entry_price"] - x["stop_init"]), 2), x["entry_price"], x["stop_init"],
                 x["net"], int(x["bars_held"]), x["adv_r"],
                 "是" if x["reached_tp"] else "否", "是" if x["back_entry"] else "否",
                 "是" if x["wick"] else "否"],
        {2: 'yyyy-mm-dd hh:mm', 5: '0.00', 6: '0.00', 7: '0.00', 8: MONEY, 10: '0.00'})
    r += 1
r += 1
ws3.cell(row=r, column=1, value="分类汇总（PRO-EQ 24 笔止损）").font = SUB_FONT; r += 1
put(ws3, r, ["类别", "笔数", "占比%", "止损共亏(U)", "含义"], bold=True); r += 1
for cat, n, pct, loss, meaning in [
    ("WOULD_WIN（冤枉）", 10, 41.7, -109.18, "出场后 30 根内到过止盈；但 3 笔要先扛 6–12R 逆向（06-26 空 12.06R、11-03 空 8.83R、08-28 多 5.77R）"),
    ("NECESSARY（必要）", 9, 37.5, -174.20, "出场后又逆向 ≥1R、没到止盈；止损省下 306.50U"),
    ("DEAD（thesis 已死）", 2, 8.3, -49.12, "没到止盈、也没回过入场价"),
    ("GREY（灰色）", 3, 12.5, -88.04, "回过入场价、没到止盈，本可保本走"),
]:
    put(ws3, r, [cat, n, pct, loss, meaning], {3: '0.0', 4: MONEY})
    r += 1
put(ws3, r, ["合计", 24, 100.0, -420.54, "冤枉机会成本 263.95U vs 必要止损省下 306.50U，基本打平；16/24 笔出场根收回止损内（影线）；6 笔 3 根内就止损"], bold=True)
r += 2
ws3.cell(row=r, column=1, value="被 PRO 门滤掉的 22 笔止损（它们若进场会怎样）").font = SUB_FONT; r += 1
put(ws3, r, ["类别", "笔数", "占比%", "止损共亏(U)", "含义"], bold=True); r += 1
for cat, n, pct, loss, meaning in [
    ("WOULD_WIN（冤枉）", 12, 54.5, -127.14, "冤枉比例更高：毒瘤桶止损仅 1.45–5.54 点，噪音一扫就掉"),
    ("NECESSARY（必要）", 5, 22.7, -68.94, ""),
    ("DEAD", 1, 4.5, -30.08, ""),
    ("GREY", 4, 18.2, -89.90, ""),
]:
    put(ws3, r, [cat, n, pct, loss, meaning], {3: '0.0', 4: MONEY})
    r += 1
r += 1
ws3.cell(row=r, column=1, value="三个为什么").font = SUB_FONT; r += 1
for line in [
    "为什么会止损：E1 是反转单，止损贴在 C 点极值、零缓冲；5 分钟噪音就能捅破 2–8 点的止损，16/24 笔出场根收回止损内。反转是 70/30 的命题，止损是给 30% 定价（每笔约 -1R）。",
    "为什么要止损：C 点极值破了，“调整结束”的前提就死了。9 笔必要止损出场后又逆向 1–3.7R；10 笔冤枉里 3 笔要先扛 6–12R 逆向——扛 12R 博 1.5R 是赌命。止损赚的是确定性（每笔最多 -1R）。",
    "为什么要进场：ABC 走完 + 确认阳线，57 笔止盈 70.4%、均赢 +26.70U；期望值 70.4%×1.5R − 29.6%×1R > 0。进场赌 ABC 走完后的掉头，止损赌 C 点极值这条线——线破了认赔走人，线没破拿着等 1.5R。",
]:
    ws3.cell(row=r, column=1, value=line).alignment = Alignment(wrap_text=True, vertical="top")
    ws3.merge_cells(start_row=r, start_column=1, end_row=r, end_column=13)
    r += 1

# ===== Sheet 4: 进场优化 =====
ws4 = sheet("进场优化", ["方向", "实测结果", "净值变化(U)", "结论"], [22, 30, 13, 62])
r = 2
for row in [
    ("G1 极窄止损门", "引擎 63 笔、45 TP/18 SL、+1049.41U、PF 3.775", -52.10, "不成立：误伤 12 笔止盈（+94.50U）> 拦下 6 笔止损（+42.40U）；空头 rbr<0.15 是赢钱桶（11 TP vs 4 SL）"),
    ("G2 影线猎杀复活", "3 笔复活全止盈、+69.51U（07-13 +29.35、08-17 +25.47、11-02 +14.69）", 69.51, "成立：PRO+G2 +1171.02U；仅影线标准 2 笔 +44.04U（08-17 出场根收穿止损）；样本仅 3 笔"),
    ("G3 Limit 50% 回踩", "risk>8.5 的 44 笔 +852.75→+480.75U", -372.00, "大败：7 笔踏空全是原止盈单（丢 -234.57U）；10-01 只省 2.45U，不是提案说的救回 19.34U"),
    ("E2-A 确认线升级", "拦下 13 TP（+181.11U）换 6 SL（-83.68U）", -264.79, "不成立：通过率 TP 77% vs SL 75%，基本不分层"),
    ("E2-B 吃掉前根 50%", "只滤掉 2/81 笔", 0.00, "几乎恒成立，等于没加"),
]:
    put(ws4, r, list(row), {3: MONEY})
    r += 1
r += 1
ws4.cell(row=r, column=1, value="G2 三笔复活明细（真实模拟：下一根收盘价重进、原止损/原止盈）").font = SUB_FONT; r += 1
put(ws4, r, ["复活入场(UTC)", "方向", "原单止损(U)", "复活进场价", "原入场价", "原止损价", "原止盈价", "结果", "复活净(U)", "1.5手复活净(U)"], bold=True); r += 1
for row in [
    ("2026-07-13 22:05", "short", -15.74, 4001.76, 3998.44, 4006.13, 3986.91, "TP", 29.35, 44.03),
    ("2026-08-17 05:15", "long", -14.54, 4392.87, 4395.15, 4388.06, 4405.79, "TP", 25.47, 38.20),
    ("2026-11-02 20:35", "long", -8.42, 3941.40, 3942.88, 3938.85, 3948.93, "TP", 14.69, 22.04),
]:
    put(ws4, r, list(row), {3: MONEY, 4: '0.00', 5: '0.00', 6: '0.00', 7: '0.00', 9: MONEY, 10: MONEY})
    r += 1
r += 1
ws4.cell(row=r, column=1, value="对提案文本的纠错").font = SUB_FONT; r += 1
for line in [
    "1. §2 三种情景是编的：作者自认没有 57 笔止盈明细；实数误伤 12 笔（+94.50U），比它“保守情景”的 8 笔还多；三情景表（净值 +1140~+1200U、PF 4.02~4.17）全部作废。",
    "2. G2 数字算错两处：漏算每笔 0.36U 手续费；按原入场价算 1.5R，没算真实复活价。实测 +69.51U（比它算的 +56.43U 更好，但原因不同）。",
    "3. G3 的 10-01 宣称是错的：不是“救回 -19.34U”，是 -19.34→-16.89U，只省 2.45U。",
    "4. §3 资金曲线叙事是编的：没算过曲线就写“9–10 月回撤缩减 35%”“11 月初最陡峭新高”。实测 G1 的 7 月月度从 +81.85U 跌到 +39.97U。",
    "5. 附的脚本跑不起来：引用的字段（box_range、risk、sl_price、pnl、outcome、wick_sl、post_adv_r、post_hit_tp）在交易明细 CSV 里不存在；G2 逻辑凭空加一笔合成止盈、没有在 K 线上模拟复活单。",
    "6. “假 C 点”诊断本身没错（6 笔冤枉单出场后又逆向 1.4–12R），但修法是 G2 不是 G1。",
]:
    ws4.cell(row=r, column=1, value=line).alignment = Alignment(wrap_text=True, vertical="top")
    ws4.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
    r += 1

# ===== Sheets 5-7: trade detail =====
def detail_sheet(title, trades):
    ws = sheet(title, ["入场时间(UTC)", "出场时间(UTC)", "方向", "模式", "箱体", "评分", "入场价", "止损价", "止盈价", "出场价", "出场原因", "持仓(根)", "毛利(U)", "净盈亏(U)", "手数(手)", "累计权益(U)", "备注"],
               [17, 17, 8, 16, 8, 8, 11, 11, 11, 11, 10, 9, 11, 11, 8, 13, 12])
    eq = 1000.0
    r = 2
    for t in sorted(trades, key=lambda x: int(x["exit_time"])):
        eq += float(t["net"])
        note = "复活重进" if t.get("mode") == "G2_reentry" else ""
        put(ws, r, [dt(t["entry_time"]), dt(t["exit_time"]), "空" if t["direction"] == "short" else "多", t.get("mode", ""),
                    round(float(t["box_width"]), 1), float(t.get("score") or 0),
                    float(t["entry_price"]), float(t["stop_init"]), float(t["tp_price"]),
                    float(t["exit_price"]), t["exit_reason"], int(t["bars_held"]),
                    float(t["gross"]), float(t["net"]), round(float(t["size"]) * 0.02, 2), round(eq, 2), note],
            {1: 'yyyy-mm-dd hh:mm', 2: 'yyyy-mm-dd hh:mm', 7: '0.00', 8: '0.00', 9: '0.00',
             10: '0.00', 13: MONEY, 14: MONEY, 15: '0.00', 16: MONEY})
        r += 1
    ws.freeze_panes = "D2"
    n_tp = sum(1 for t in trades if t["exit_reason"] == "TP")
    n_sl = sum(1 for t in trades if t["exit_reason"] == "SL")
    put(ws, r, ["合计", "", "", "", "", "", "", "", "", "",
                f"{n_tp} TP / {n_sl} SL", "", sum(float(t["gross"]) for t in trades),
                sum(float(t["net"]) for t in trades), "", round(eq, 2), ""],
        {13: MONEY, 14: MONEY, 16: MONEY}, bold=True)
    return ws


detail_sheet("明细-PRO-DYN+G2", dyn_g2)
detail_sheet("明细-PRO-EQ+G2", pro_g2)
detail_sheet("明细-PRO-EQ", pro_eq)

wb.save(OUT)
print("saved:", OUT)

# ---------- verify: reopen and spot-check ----------
wb2 = openpyxl.load_workbook(OUT, data_only=True)
print("sheets:", wb2.sheetnames)
for name in wb2.sheetnames:
    ws = wb2[name]
    print(f"  {name}: {ws.max_row} rows x {ws.max_column} cols")
ws = wb2["总览"]
print("总览 A4/B4:", ws["A4"].value, ws["B4"].value)
ws = wb2["明细-PRO-DYN+G2"]
print("PRO-DYN+G2 明细合计净值:", ws.cell(row=ws.max_row, column=14).value)
ws = wb2["明细-PRO-EQ+G2"]
print("PRO-EQ+G2 明细合计净值:", ws.cell(row=ws.max_row, column=14).value)
ws = wb2["明细-PRO-EQ"]
print("PRO-EQ 明细合计净值:", ws.cell(row=ws.max_row, column=14).value)
