#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PRO-EQ 止损深度解剖 (2026-11-08, user order: list the real stop-outs,
re-examine, and explain why this structure stops out, why it MUST stop out,
and why it enters at all).
Method: for every SL trade, look 30 bars past the exit on real bars:
  - did price later reach the TP level?        -> shakeout (bad stop)
  - how much further did price go against?     -> what the stop saved
  - did price ever come back to the entry?     -> was the thesis dead?
Categories:
  WOULD_WIN : reached TP within 30 bars after exit (stop cost a winner)
  NECESSARY : adverse excursion >= 1.0R beyond the stop, no TP (stop saved >=1R)
  DEAD      : no TP, never returned to entry, adverse < 1.0R (thesis dead, sat underwater)
  GREY      : returned to entry, no TP (would have been ~breakeven)
Data: data/XAUUSD_M5_fresh_20261108.csv (validated).
"""
import csv
from datetime import datetime, timezone

DATA = "/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261108.csv"
BASE = "/home/hatch/workspace/mt5-trader/research/"


def load_bars(path):
    bars = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row["time"])
            bars.append({"time": int(t.timestamp()),
                         "open": float(row["open"]), "high": float(row["high"]),
                         "low": float(row["low"]), "close": float(row["close"])})
    bars.sort(key=lambda b: b["time"])
    return bars


def load_trades(p):
    return list(csv.DictReader(open(p)))


def num(r, k):
    return float(r[k])


def parse_t(s):
    """Accept epoch int/str OR 'YYYY-MM-DD HH:MM' (UTC)."""
    try:
        return int(s)
    except (TypeError, ValueError):
        return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp())


def fmt(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%m-%d %H:%M")


bars = load_bars(DATA)
idx_of = {b["time"]: i for i, b in enumerate(bars)}
pro = load_trades(BASE + "fixedpro-q1-A-C1-opt-pro-pro-eq-trades-20261108.csv")
opt = load_trades(BASE + "fixedpro-q1weak-A-C1-opt-eq-trades-20261108.csv")
print(f"bars={len(bars)} PRO n={len(pro)} OPT n={len(opt)}")


def risk_of(r):
    e = num(r, "entry_price"); s = num(r, "stop_init")
    return (e - s) if r["direction"] == "long" else (s - e)


def dissect(trades, tag, window=30):
    """Post-exit anatomy for every SL trade in `trades`."""
    sls = [r for r in trades if r["exit_reason"] == "SL"]
    print(f"\n=== {tag}: {len(sls)} SL trades ===")
    cats = {"WOULD_WIN": [], "NECESSARY": [], "DEAD": [], "GREY": []}
    for r in sls:
        ei = idx_of[parse_t(r["exit_time"])]
        d = 1 if r["direction"] == "long" else -1
        entry = num(r, "entry_price"); stop = num(r, "stop_init")
        tp = num(r, "tp_price"); risk = risk_of(r)
        win = bars[ei + 1: ei + 1 + window]
        if not win:
            cats["DEAD"].append((r, None, None, None, None))
            continue
        # adverse excursion beyond the stop, in R
        if d == 1:
            worst = min(b["low"] for b in win)
            adv_r = (stop - worst) / risk
            reached_tp = any(b["high"] >= tp for b in win)
            back_to_entry = any(b["high"] >= entry for b in win)
        else:
            worst = max(b["high"] for b in win)
            adv_r = (worst - stop) / risk
            reached_tp = any(b["low"] <= tp for b in win)
            back_to_entry = any(b["low"] <= entry for b in win)
        # exit-bar wick: did the exit bar close back inside (favourable side)?
        eb = bars[ei]
        wick = (eb["close"] > stop) if d == 1 else (eb["close"] < stop)
        if reached_tp:
            cat = "WOULD_WIN"
        elif adv_r >= 1.0:
            cat = "NECESSARY"
        elif back_to_entry:
            cat = "GREY"
        else:
            cat = "DEAD"
        cats[cat].append((r, adv_r, reached_tp, back_to_entry, wick))
    # --- per-trade listing ---
    for cat in ("WOULD_WIN", "NECESSARY", "DEAD", "GREY"):
        for (r, adv_r, rtp, bte, wick) in cats[cat]:
            d = r["direction"]
            print(f"  [{cat:10s}] {fmt(parse_t(r['entry_time']))} {d:5s} bw={num(r,'box_width'):5.1f} "
                  f"risk={risk_of(r):5.2f} entry={num(r,'entry_price'):.2f} stop={num(r,'stop_init'):.2f} "
                  f"net={num(r,'net'):+.2f} 持仓{int(r['bars_held']):2d}根 "
                  f"出场后30根: 逆向再走{adv_r if adv_r is None else round(adv_r,2)}R "
                  f"{'到过TP' if rtp else '未到TP'} {'回过入场' if bte else '没回入场'} "
                  f"{'出场根收回止损内(影线)' if wick else '出场根收穿止损'}")
    # --- aggregates ---
    print(f"  -- {tag} 汇总 --")
    for cat in ("WOULD_WIN", "NECESSARY", "DEAD", "GREY"):
        sub = cats[cat]
        if not sub:
            print(f"  {cat:10s}: 0 笔")
            continue
        loss = sum(num(r, "net") for r, *_ in sub)
        print(f"  {cat:10s}: {len(sub)} 笔 ({100*len(sub)/len(sls):.1f}%) 止损共亏 {loss:.2f}U")
    # money: what shakeouts cost vs what necessary stops saved
    ww = cats["WOULD_WIN"]
    cost = 0.0
    for r, *_ in ww:
        tp_net = 3.0 * risk_of(r) - 0.36  # 1.5R TP at 1.0 size
        cost += tp_net - num(r, "net")
    nc = cats["NECESSARY"]
    saved = sum(max(0.0, adv) * risk_of(r) * 2.0 for r, adv, *_ in nc if adv is not None)
    print(f"  影线/冤枉止损的机会成本 (WOULD_WIN 本可赚到的 - 实际亏的): {cost:.2f}U")
    print(f"  必要止损省下的钱 (出场后又逆向 >=1R 部分, 按最差点算): {saved:.2f}U")
    wicks = sum(1 for cat in cats.values() for (_, _, _, _, w) in cat if w)
    print(f"  出场根收回止损内的影线止损: {wicks} 笔 / {len(sls)} 笔")
    quick = sum(1 for r in sls if int(r["bars_held"]) <= 3)
    print(f"  3 根内就止损 ( thesis 当场证伪): {quick} 笔 / {len(sls)} 笔")
    return cats


pro_cats = dissect(pro, "PRO-EQ 24 笔止损")
# the 22 SLs the PRO gate filtered out (in OPT-EQ, not in PRO-EQ)
pro_keys = {(parse_t(r["entry_time"]), r["direction"]) for r in pro}
filtered = [r for r in opt if (parse_t(r["entry_time"]), r["direction"]) not in pro_keys]
print(f"\n被 PRO 门滤掉的 OPT-EQ 交易: {len(filtered)} 笔, 其中止损 "
      f"{sum(1 for r in filtered if r['exit_reason']=='SL')} 笔, 净值 {sum(num(r,'net') for r in filtered):+.2f}U")
filt_cats = dissect(filtered, "被滤掉的 22 笔止损 (它们若进场会怎样)")
