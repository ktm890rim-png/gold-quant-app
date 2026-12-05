#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ULTRA 轮新 Excel：复制原三轮结论汇总 7 张表原样不动，新增 4 张表：
总览-ULTRA | PRO-ULTRA核验 | 明细-ULTRA-A | 明细-ULTRA-B。
全部 headline 数字取自 fixedpro-q1-ULTRA-summary-20261108.json
（已由 ultra-verify-independent-20261108.py 从明细 CSV 独立重算，23/23 一致）。
计价口径：0.02 手 = 每点 2U；0.03 手 = 每点 3U；手续费 0.36U/笔（0.03 手档 0.54U）。
"""
import csv, json
from datetime import datetime, timezone

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

BASE = "/home/hatch/workspace/mt5-trader/research/"
SRC = BASE + "fixedpro-q1-三轮结论汇总-20261108.xlsx"
OUT = BASE + "fixedpro-q1-三轮结论汇总-20261108-ULTRA.xlsx"

S = json.load(open(BASE + "fixedpro-q1-ULTRA-summary-20261108.json"))
V = {v["tag"]: v for v in S["variants"]}
C = S["controls"]

HDR_FILL = PatternFill("solid", fgColor="1F4E78")
HDR_FONT = Font(bold=True, color="FFFFFF", size=11)
TITLE_FONT = Font(bold=True, size=13)
SUB_FONT = Font(bold=True, size=11)
MONEY = '#,##0.00'
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def load_csv(p):
    return list(csv.DictReader(open(p)))


def dt(ts):
    return datetime.fromtimestamp(int(float(ts)), timezone.utc).replace(tzinfo=None)


def put(ws, row, values, fmts=None, bold=False):
    for i, v in enumerate(values, start=1):
        c = ws.cell(row=row, column=i, value=v)
        c.border = BORDER
        c.font = Font(bold=bold, size=11)
        if fmts and fmts.get(i):
            c.number_format = fmts[i]
        if isinstance(v, str) and len(v) > 40:
            c.alignment = Alignment(wrap_text=True, vertical="top")


def new_sheet(wb, title, headers, widths):
    ws = wb.create_sheet(title)
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=1, column=i, value=h)
        c.font = HDR_FONT; c.fill = HDR_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    return ws


wb = openpyxl.load_workbook(SRC)
print("copied sheets:", wb.sheetnames)

# ===== Sheet: 总览-ULTRA =====
ws = new_sheet(wb, "总览-ULTRA",
               ["候选", "净值(U)", "PF", "回撤(U)", "Calmar", "笔数", "止盈", "止损", "胜率%",
                "样本内PF", "样本外PF", "分月正", "提案宣称净值(U)", "与提案差(U)", "结论"],
               [22, 11, 9, 10, 9, 8, 8, 8, 9, 10, 10, 8, 14, 11, 40])
ws["A1"] = "ULTRA 轮总览（2026-11-08，外部提案 4 漏洞 + 5 引擎 + 组合 A/B 的引擎级实测；提案数字一律不采信，只认引擎）"
ws.merge_cells("A1:O1")
ws["A1"].font = TITLE_FONT
r = 2
rows = [
    ("ULTRA-B ★组合净值最高", V["ultra-b"], 1743.80,
     "过线但远低于提案：提案多算 +285.53U；仍低于 PRO-DYN+G2（+1607.48U）149.21U"),
    ("ULTRA-B + rbr≤0.20", V["ultra-b-rbr"], None,
     "加 rbr 后净值 -1.55U、PF 略升 4.828，基本没区别"),
    ("PRO-DYN + G2（现行最优）", C["PRO-DYN+G2"], None,
     "第十轮最优候选，仍是净值第一；ULTRA-B 没超过它"),
    ("ULTRA-A ★组合最稳", V["ultra-a"], 1242.73,
     "过线；提案多算 +28.01U；PF 4.737 / 回撤 43.42U，比 PRO-EQ+G2 好"),
    ("ULTRA-A 基线（无 G2）", S["combos"]["ULTRA-A"]["base"], None,
     "T-Gate 代码版 + rbr≤0.20：72 笔 +1180.18U / PF 4.867"),
    ("ULTRA-B 基线（无 G2）", S["combos"]["ULTRA-B"]["base"], None,
     "T-Gate 代码版 + V-Sizing 代码版：74 笔 +1401.67U / PF 4.864"),
    ("PRO-EQ + G2（现行最稳）", C["PRO-EQ+G2"], None,
     "第十轮最稳候选，无杠杆、回撤 48.20U"),
    ("PRO-EQ（基线）", C["PRO-EQ"], None, "基线断言，一字不差"),
    ("PRO-DYN（基线）", C["PRO-DYN"], None, "基线断言，一字不差"),
]
for name, v, claim, note in rows:
    vals = [name, v["net"], v["pf"], v["dd"], v["calmar"], v["trades"], v["tp"], v["sl"],
            v["win_rate"], v["is_pf"], v["oos_pf"], f"{v['pos_months']}/7",
            claim if claim else "", (claim - v["net"]) if claim else "", note]
    put(ws, r, vals, {2: MONEY, 3: '0.000', 4: MONEY, 5: '0.00', 9: '0.0',
                      10: '0.00', 11: '0.00', 13: MONEY, 14: MONEY},
        bold=("★" in name))
    r += 1
r += 1
ws.cell(row=r, column=1, value="分月净值（出场时间口径，U）").font = SUB_FONT; r += 1
months = ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
put(ws, r, ["候选"] + months + ["合计"], bold=True); r += 1
for name, v in (("ULTRA-A", V["ultra-a"]), ("ULTRA-B", V["ultra-b"]),
                ("ULTRA-B+rbr", V["ultra-b-rbr"]), ("PRO-DYN+G2", C["PRO-DYN+G2"]),
                ("PRO-EQ+G2", C["PRO-EQ+G2"])):
    put(ws, r, [name] + [v["monthly"].get(mm, 0.0) for mm in months] + [v["net"]],
        {i: MONEY for i in range(2, 10)})
    r += 1
put(ws, r, ["提案 A"] + [106.68, 262.72, 111.20, 305.26, 158.26, 96.95, 201.66, 1242.73],
    {i: MONEY for i in range(2, 10)}); r += 1
put(ws, r, ["提案 B"] + [136.47, 337.76, 166.18, 455.39, 225.13, 142.34, 280.53, 1743.80],
    {i: MONEY for i in range(2, 10)}); r += 1
r += 1
ws.cell(row=r, column=1, value="三句结论").font = SUB_FONT; r += 1
for line in [
    "1. 组合都过线，但提案数字全错：A 实测 +1214.72U（提案 +1242.73U，多算 28.01U）；B 实测 +1458.27U（提案 +1743.80U，多算 285.53U）。错因：提案把带未来函数的 G2（只赢不输的 3 笔）直接搬进因果组合，因果版 G2 实际 9 进 2 赢 7 输。",
    "2. 两个组合都没超过现行最优 PRO-DYN+G2（+1607.48U）：B 比它少 149.21U；A 只比 PRO-EQ+G2（+1171.02U）好 43.70U。T-Gate 是真金（代码版 +80.22U），V-Sizing 与 Path-Defense 是负优化，Regime-TP 回撤代价太大。",
    "3. 建议：只给建议、不自动接线。A/B 若要进模拟盘，A 更稳（固定 0.02 手、回撤 43.42U）；B 的 0.03 手杠杆与 51.29U 回撤要她另点。保留：阈值全窗口挑、样本外仅 16–17 笔、G2 仅 9 笔、T-Gate 桶样本小（12 时 7 笔、19–20 时 5 笔）。",
    "计价口径：0.02 手 = 每点 2U；0.03 手 = 每点 3U；手续费 0.36U/笔（0.03 手档 0.54U/笔）。PF 按净值符号算（净值>0 为赢、≤0 为亏，与引擎 stats() 一致）。",
]:
    ws.cell(row=r, column=1, value=line).alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=15)
    r += 1

# ===== Sheet: PRO-ULTRA核验 =====
ws2 = new_sheet(wb, "PRO-ULTRA核验",
                ["变体", "笔数", "止盈", "止损", "净值(U)", "PF", "回撤(U)", "Calmar", "胜率%",
                 "样本内PF", "样本外PF", "过线", "结论"],
                [26, 8, 8, 8, 11, 9, 10, 9, 9, 10, 10, 8, 58])
r = 2
vrows = [
    ("E1 Causal-G2（确认根收盘价）", V["causal-g2"],
     "11 进 2 赢 7 输 +2 止损，净 +28.58U；远低于未来函数版 +69.51U；11-02 超调 0.352R 不合格"),
    ("E1 Causal-G2 晚一根（敏感性）", V["causal-g2-late1"],
     "11 进 2 赢 7 输，净 +35.54U；晚一根反而好 6.96U，复活价差一根影响小"),
    ("E1 仅超调（无次根确认）", V["causal-g2-overshoot-only"],
     "11 进 1 赢，净 +2.75U；08-17 因无确认、复活价收穿止损变 -0.36U 划单，确认条件值 +25.83U"),
    ("E1 超调≤0.25R", V["causal-g2-overshoot025"],
     "与 0.18R 完全相同：0.18–0.25R 区间零候选，阈值不敏感"),
    ("E1 Causal-G2（DYN 仓位）", V["causal-g2-dyn"],
     "92 笔 +1546.08U / PF 3.646 / 回撤 65.13U；仍低于 PRO-DYN+G2 +1607.48U"),
    ("E2 T-Gate 代码版", V["tgate-code"],
     "74 笔 +1181.73U / PF 4.782 / 回撤 42.62U；拦 7 笔（6SL+1TP），省 108.06U、净增 +80.22U，止损 24→18——提案数一字不差（按代码原文）"),
    ("E2 T-Gate 文字版", V["tgate-text"],
     "71 笔 +1179.22U / PF 5.090 / 回撤 38.40U；拦 10 笔（8SL+2TP），净增 +77.71U，止损 24→16"),
    ("E2 T-Gate 代码版（全豁免）", V["tgate-code-fullexempt"],
     "75 笔 +1162.73U / PF 4.508；评分≥95 豁免覆盖 12 时窗时净增只 +61.22U——06-22 12:20（95 分，-19.00U）是分歧点"),
    ("E2 T-Gate 文字版（全豁免）", V["tgate-text-fullexempt"],
     "72 笔 +1160.22U / PF 4.775；净增 +58.71U"),
    ("E3 V-Sizing 代码版", V["vsizing-code"],
     "81 笔 +1316.73U / PF 3.690；比 PRO-DYN 少 186.48U：14 笔降档，赢单少赚 242.46U、止损只省 55.98U"),
    ("E3 V-Sizing 文字版", V["vsizing-text"],
     "81 笔 +1280.21U / PF 3.778；再加 0.01 手档更差"),
    ("E4 rbr≤0.20", V["rbr020"],
     "78 笔 +1106.72U / PF 3.723；砍 3 笔（06-16 +8.85、10-09 -6.76、11-03 -7.30），净 +5.21U"),
    ("E5 Path-Defense MAE≥0.70R", V["pathdefense-mae70"],
     "81 笔 +885.72U；14 笔保本：救回止损 98.64U，误杀止盈 277.50U，净 -215.79U——大败"),
    ("E5 Path-Defense MAE≥0.80R", V["pathdefense-mae80"],
     "81 笔 +998.04U；8 笔保本：救 71.76U、杀 175.23U，净 -103.47U"),
    ("E5 Path-Defense MAE≥0.90R", V["pathdefense-mae90"],
     "81 笔 +1067.50U；3 笔保本：救 29.92U、杀 63.93U，净 -34.01U；阈值越严亏得越少，但全亏"),
    ("E6 Regime-TP 2.0R", V["regime-tp20"],
     "79 笔 +1144.75U / PF 3.535；净 +43.24U 但回撤 +20.02U（68.22U）、止损 24→26，1 笔 END +44.12U 未结算"),
    ("E6 Regime-TP 1.8R", V["regime-tp18"],
     "80 笔 +1146.27U / PF 3.629；回撤同样 68.22U"),
    ("E6 Regime-TP 2.0R（DYN）", V["regime-tp20-dyn"],
     "79 笔 +1582.69U / PF 3.673；回撤 88.68U，全场最差之一"),
    ("ULTRA-A", V["ultra-a"], "组合见总览-ULTRA"),
    ("ULTRA-B", V["ultra-b"], "组合见总览-ULTRA"),
    ("ULTRA-B + rbr≤0.20", V["ultra-b-rbr"], "组合见总览-ULTRA"),
]
for name, v, note in vrows:
    passed = "是" if v["pass"]["overall"] else "否"
    put(ws2, r, [name, v["trades"], v["tp"], v["sl"], v["net"], v["pf"], v["dd"], v["calmar"],
                 v["win_rate"], v["is_pf"], v["oos_pf"], passed, note],
        {5: MONEY, 6: '0.000', 7: MONEY, 8: '0.00', 9: '0.0', 10: '0.00', 11: '0.00'})
    r += 1
r += 1
ws2.cell(row=r, column=1, value="四漏洞核验 verdict（提案数 vs 实算数）").font = SUB_FONT; r += 1
for line in [
    "V1 G2 未来函数：成立。筛选用的 post_adv_r（出场后 30 根逆向）复活当下不可知；adv 三笔 0.04/0.16/-0.18R。影线 16 笔属实（冤枉 5/必要 7/已死 2/灰色 2）。G2 行评分 0.0 却按 0.03 手执行属实（构建脚本机械 ×1.5，未继承母单评分；母单真实评分 85/95/80）。",
    "V2 风险分桶：全部属实。Risk≤3.5：14 笔 +22.18U，止盈 +3.24～+8.85U；3.5–12：46 笔 +560.31U；Risk>12：21 笔 +519.02U（占 47.1%），止损 -25.42～-32.70U（DYN 0.03 手档 -38.13～-49.05U）。DYN 回撤 63.93U = 07-13 00:50（-40.32U）+ 07-13 20:30（-23.61U）一字不差。",
    "V3 时段切片：笔数/胜率/净值 7 桶全对；PF 提案用净值口径（6/7 对），22–23 桶 PF 2.89 错（实算净值 2.46/毛利 2.55，系抄 07–11 桶格）。T-Gate 提案数（拦 6SL/省 108.06U/净增 80.22U/24→18）与代码原文版引擎一字不差；若按提案文字（≥95 豁免覆盖 12 时窗）则为 +61.22U——数字与文字自相矛盾，分歧只差 06-22 12:20 一笔。",
    "V4 rbr 0.20：全部属实。78 笔 +1106.72U / PF 3.723 / 止损 22 笔；被砍 3 笔身份无误（06-16 +8.85U、10-09 -6.76U、11-03 -7.30U）。口径说明：提案的逆向 3.15R/8.83R 是出场后 48 根（4 小时）口径，24 根口径 11-03 只有 7.60R。",
]:
    ws2.cell(row=r, column=1, value=line).alignment = Alignment(wrap_text=True, vertical="top")
    ws2.merge_cells(start_row=r, start_column=1, end_row=r, end_column=13)
    r += 1

# ===== Sheets: 明细-ULTRA-A / 明细-ULTRA-B =====
def detail_sheet(title, trades):
    ws = new_sheet(wb, title,
                   ["入场时间(UTC)", "出场时间(UTC)", "方向", "模式", "箱体", "评分", "入场价",
                    "止损价", "止盈价", "出场价", "出场原因", "持仓(根)", "毛利(U)", "净盈亏(U)",
                    "手数(手)", "累计权益(U)", "备注"],
                   [17, 17, 8, 16, 8, 8, 11, 11, 11, 11, 10, 9, 11, 11, 8, 13, 12])
    eq = 1000.0
    r = 2
    for t in sorted(trades, key=lambda x: int(float(x["exit_time"]))):
        eq += float(t["net"])
        note = "复活重进" if t.get("mode") == "G2_reentry" else ""
        score = float(t["score"]) if t.get("score") not in ("", None) else 0.0
        put(ws, r, [dt(t["entry_time"]), dt(t["exit_time"]),
                    "空" if t["direction"] == "short" else "多", t.get("mode", ""),
                    round(float(t["box_width"]), 1), score,
                    float(t["entry_price"]), float(t["stop_init"]), float(t["tp_price"]),
                    float(t["exit_price"]), t["exit_reason"], int(float(t["bars_held"])),
                    float(t["gross"]), float(t["net"]), round(float(t["size"]) * 0.02, 2),
                    round(eq, 2), note],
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


tr_a = load_csv(BASE + "fixedpro-q1-ULTRA-ultra-a-trades-20261108.csv")
tr_b = load_csv(BASE + "fixedpro-q1-ULTRA-ultra-b-trades-20261108.csv")
detail_sheet("明细-ULTRA-A", tr_a)
detail_sheet("明细-ULTRA-B", tr_b)

wb.save(OUT)
print("saved:", OUT)

# ---------- verify: reopen, check sheets + recompute headlines from detail sheets ----------
wb2 = openpyxl.load_workbook(OUT, data_only=True)
print("sheets:", wb2.sheetnames)
assert wb2.sheetnames[:7] == ["总览", "PRO核验", "止损解剖", "进场优化", "明细-PRO-DYN+G2",
                              "明细-PRO-EQ+G2", "明细-PRO-EQ"], "原 7 表顺序/名称变了！"
assert wb2.sheetnames[7:] == ["总览-ULTRA", "PRO-ULTRA核验", "明细-ULTRA-A", "明细-ULTRA-B"]
for name in wb2.sheetnames:
    ws = wb2[name]
    print(f"  {name}: {ws.max_row} rows x {ws.max_column} cols")
for title, tag in (("明细-ULTRA-A", "ultra-a"), ("明细-ULTRA-B", "ultra-b")):
    ws = wb2[title]
    tot = ws.cell(row=ws.max_row, column=14).value
    exp = V[tag]["net"]
    print(f"{title} 合计净值 {tot:.2f} vs JSON {exp:.2f} -> {'OK' if abs(tot - exp) < 0.011 else 'FAIL'}")
    assert abs(tot - exp) < 0.011
ws = wb2["总览-ULTRA"]
print("总览-ULTRA ULTRA-B 行净值:", ws.cell(row=2, column=2).value, "ULTRA-A 行净值:", ws.cell(row=5, column=2).value)
print("ALL EXCEL CHECKS PASSED")
