#!/usr/bin/env python3
"""微策略相互搭配 + Bitget 实盘行情回放 (2026-12-09, Sophia: 要去相互搭配然后进实盘回测)
口径: 复用 mass_generation 引擎 (收线确认/次根开盘/硬止损2ATR/成本0.48价差=手续费0.36U+点差0.30@0.02手)。
干净口径: 无段标签/无经验库, 每策略独立全程回测, 组合=成员交易流加权叠加(不净额抵消);
排除 always_in 过滤器(Codex审核淘汰)。搜索只用 IS(主样本前70%+长数据前70%), OOS+长数据裁决。
"""
import numpy as np, pandas as pd, json, os, itertools, random, time, urllib.request
random.seed(42); np.random.seed(42)
HR=os.path.expanduser("~/workspace/gold-quant-app/hunter-reports")

# ---- load mass engine (truncate before full run) ----
src=open(f"{HR}/mass_generation.py").read()
cut=src.index("results={}")
g={}
exec(src[:cut],g)
DATASETS,run_dataset=g["DATASETS"],g["run_dataset"]

reg=json.load(open(f"{HR}/micro-strategy-mass-20261209.json"))
S=reg["strategies"]
# candidates: gate-passed, H1/H4, no always_in, per-cluster best by long IS PF (IS only)
cand=[s for s in S if s["evidence"]=="core-candidate" and s["tf"] in("H1","H4")
      and s["filter"]!="always_in" and s.get("cluster") is not None
      and s["long"] and s["long"]["trades"]>=50]
by_cluster={}
for s in cand:
    c=s["cluster"]
    key=(s["long"]["is_pf"],s["main"]["is_pf"])
    if c not in by_cluster or key>by_cluster[c][0]: by_cluster[c]=(key,s)
reps=[v[1] for v in by_cluster.values()]
reps.sort(key=lambda s:-(s["long"]["is_pf"]+s["main"]["is_pf"]))
# family diversity cap: base family prefix max 4, total 120
def basefam(f):
    for p in ["ma_trend","ma_cross","ema_cross","ichimoku","tk_cross","supertrend","macd","adx_dmi",
              "donchian","tsmom","rsi_mom","cci","aroon","keltner","bollinger","vwap","hhhl","fvg",
              "atr_trail","roc","hull","vortex"]:
        if f.startswith(p): return p
    return f
sel=[]; famcnt={}
for s in reps:
    b=basefam(s["family"])
    if famcnt.get(b,0)>=4: continue
    sel.append(s); famcnt[b]=famcnt.get(b,0)+1
    if len(sel)>=120: break
print(f"gate-passed H1/H4 no-AI: {len(cand)}, clusters {len(by_cluster)}, selected {len(sel)}",flush=True)
print("families:",famcnt,flush=True)

# ---- rerun selected on main+long per tf, get stats rows + daily pnl ----
# stats row layout: ntr,win,gw,gl,net,maxdd, is_ntr,is_gw,is_gl,is_net, oos_ntr,oos_gw,oos_gl,oos_net, worst,best
data={}  # id -> {main_row,long_row,main_daily,long_daily,main_dates,long_dates}
for tf in ["H1","H4"]:
    sub=[s for s in sel if s["tf"]==tf]
    if not sub: continue
    combos=[(s["family"],s["tf"],s["filter"],s["exit"],s["dir"]) for s in sub]
    om,dm=run_dataset(f"combo_main_{tf}",DATASETS[f"main_{tf}"][0],combos)
    ol,dl=run_dataset(f"combo_long_{tf}",DATASETS[f"long_{tf}"][0],combos)
    md=pd.factorize(pd.to_datetime(DATASETS[f"main_{tf}"][0].time).dt.date)[1]
    ld=pd.factorize(pd.to_datetime(DATASETS[f"long_{tf}"][0].time).dt.date)[1]
    for i,s in enumerate(sub):
        data[s["id"]]={"meta":s,"main_row":om[i],"long_row":ol[i],
                       "main_daily":dm[i].astype(float),"long_daily":dl[i].astype(float),
                       "main_dates":md,"long_dates":ld}
ids=list(data)
# IS day cutoff: 70% of bars -> date at split bar
def split_date(tf,which):
    df=DATASETS[f"{which}_{tf}"][0]; return pd.to_datetime(df.time).dt.date.iloc[int(len(df)*0.7)]
# align daily to common date index per dataset (union)
def align(which):
    alldates=sorted(set().union(*[set(data[i][f"{which}_dates"]) for i in ids]))
    idx={d:k for k,d in enumerate(alldates)}
    M=np.zeros((len(ids),len(alldates)))
    for r,i in enumerate(ids):
        for d,v in zip(data[i][f"{which}_dates"],data[i][f"{which}_daily"]): M[r,idx[d]]=v
    return M,alldates
Mm,mdates=align("main"); Ml,ldates=align("long")
# IS masks by date (use H1 split dates; H4 approx same)
mcut=split_date("H1","main"); lcut=split_date("H1","long")
m_is=np.array([d<mcut for d in mdates]); l_is=np.array([d<lcut for d in ldates])
print("main days",len(mdates),mdates[0],mdates[-1],"IS<",mcut,"| long days",len(ldates),ldates[0],ldates[-1],"IS<",lcut,flush=True)

def pf(gw,gl): return float(gw/gl) if gl>0 else (9.99 if gw>0 else 0.0)
def combo_stats(member_idx,w):
    """w: weights sum=1 (total exposure = one 0.02-lot unit). Returns dict."""
    out={}
    for which,M,mask in [("main",Mm,m_is),("long",Ml,l_is)]:
        daily=w@M[member_idx]
        for seg,m in [("is",mask),("oos",~mask),("full",np.ones(len(daily),bool))]:
            d=daily[m]; eq=np.cumsum(d); peak=np.maximum.accumulate(np.concatenate([[0],eq]))[1:]
            dd=float(np.min(eq-peak)) if len(eq) else 0.0
            out[f"{which}_{seg}_net"]=float(d.sum()); out[f"{which}_{seg}_dd"]=dd
            out[f"{which}_{seg}_open_low"]=float(np.min(eq[:30])) if len(eq) else 0.0  # first 30 trading days
        # trade-level PF from member rows
        for seg,gi,li in [("is",7,8),("oos",11,12),("full",2,3)]:
            gw=sum(w[k]*data[ids[member_idx[k]]][f"{which}_row"][gi] for k in range(len(member_idx)))
            gl=sum(w[k]*data[ids[member_idx[k]]][f"{which}_row"][li] for k in range(len(member_idx)))
            out[f"{which}_{seg}_pf"]=pf(gw,gl)
    # avg pairwise corr on long IS daily
    if len(member_idx)>1:
        C=np.corrcoef(Ml[member_idx][:,l_is])
        iu=np.triu_indices(len(member_idx),1); out["avg_corr_long_is"]=float(np.nanmean(C[iu]))
    else: out["avg_corr_long_is"]=0.0
    return out

def score(st):
    # Sophia标准: PF高 + 回撤小 + 开局不深亏 (IS only), corr penalty
    return (0.5*(min(st["main_is_pf"],3)+min(st["long_is_pf"],3))
            - 0.6*abs(st["long_is_dd"])/1000 - 0.4*abs(st["main_is_dd"])/500
            - 0.8*abs(min(st["long_is_open_low"],0))/500
            - 0.3*max(st["avg_corr_long_is"],0))

def weights(member_idx,kind):
    if kind=="equal": return np.ones(len(member_idx))/len(member_idx)
    vol=np.array([Ml[i][l_is].std()+1e-9 for i in member_idx])
    w=1/vol; return w/w.sum()

trials=0; results=[]
def evaluate(member_idx,kind):
    global trials; trials+=1
    w=weights(member_idx,kind); st=combo_stats(member_idx,w)
    return {"members":[ids[i] for i in member_idx],"weight_kind":kind,
            "weights":[round(float(x),4) for x in w],"score_is":score(st),"stats":st}

# greedy forward from top-40 IS singles
single_scores=[]
for i in range(len(ids)):
    r=evaluate([i],"equal"); single_scores.append((r["score_is"],i))
single_scores.sort(reverse=True)
top40=[i for _,i in single_scores[:40]]
for start in top40[:10]:
    cur=[start]
    for size in range(2,7):
        best=None
        for j in top40:
            if j in cur: continue
            for kind in ["equal","vol"]:
                r=evaluate(cur+[j],kind)
                if best is None or r["score_is"]>best["score_is"]: best=r
        cur=[ids.index(m) for m in best["members"]]
        results.append(best)
# random combos 2-6 from 120
for _ in range(20000):
    k=random.randint(2,6); mem=random.sample(range(len(ids)),k)
    results.append(evaluate(mem,random.choice(["equal","vol"])))
print(f"trials evaluated: {trials}",flush=True)

# dedupe by member set+kind, rank by IS score
seen={}
for r in results:
    key=(tuple(sorted(r["members"])),r["weight_kind"])
    if key not in seen or r["score_is"]>seen[key]["score_is"]: seen[key]=r
ranked=sorted(seen.values(),key=lambda r:-r["score_is"])
top=ranked[:30]
for r in top[:10]:
    st=r["stats"]
    print(f"score{r['score_is']:.3f} {r['weight_kind']} {len(r['members'])}mem corr{st['avg_corr_long_is']:.2f} "
          f"mainIS pf{st['main_is_pf']:.2f} OOS pf{st['main_oos_pf']:.2f} net{st['main_oos_net']:.0f} | "
          f"longIS pf{st['long_is_pf']:.2f} OOS pf{st['long_oos_pf']:.2f} net{st['long_oos_net']:.0f} DD{st['long_full_dd']:.0f} open{st['long_is_open_low']:.0f} :: {r['members']}",flush=True)

json.dump({"trials":trials,"candidates":len(ids),"top30":top,
           "candidate_ids":ids},open("/tmp/combo_stage1.json","w"),indent=1)
print("stage1 saved")

# ---------- OOS distribution (honesty check) ----------
oos_pfs=np.array([r["stats"]["long_oos_pf"] for r in ranked])
print(f"ranked combos {len(ranked)}; long OOS PF median {np.median(oos_pfs):.2f}, "
      f"share>1: {(oos_pfs>1).mean():.1%}; IS-top30 long OOS PF median {np.median([r['stats']['long_oos_pf'] for r in top]):.2f}, "
      f"main OOS PF median {np.median([r['stats']['main_oos_pf'] for r in top]):.2f}",flush=True)

# ---------- Bitget live replay ----------
def fetch_bitget(interval,max_pages=250):
    rows={}; end=None
    for p in range(max_pages):
        url=f"https://api.bitget.com/api/v3/cfd/market/history-candlestick?symbol=XAUUSD.s&interval={interval}&side=buy&limit=100"
        if end: url+=f"&endTime={end}"
        req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"})
        with urllib.request.urlopen(req,timeout=20) as resp:
            d=json.load(resp)
        data=d.get("data") or []
        if not data: break
        new=0
        for r in data:
            ts=int(r[0])
            if ts not in rows: rows[ts]=r; new+=1
        oldest=min(int(r[0]) for r in data)
        if new==0: break
        end=oldest-1
        time.sleep(0.15)
    df=pd.DataFrame([{"time":pd.to_datetime(ts,unit="ms",utc=True).tz_convert(None),
                      "open":float(r[1]),"high":float(r[2]),"low":float(r[3]),"close":float(r[4])}
                     for ts,r in sorted(rows.items())])
    return df
bg_h1=fetch_bitget("1h")
print(f"Bitget H1 bars {len(bg_h1)} {bg_h1.time.iloc[0]} -> {bg_h1.time.iloc[-1]}",flush=True)
bg_h1.to_csv("/tmp/bitget_xauusd_h1.csv",index=False)
resample=g["resample"]
bg={"H1":bg_h1,"H4":resample(bg_h1,"4h")}

top3=[]; seen_mem=set()
for r in ranked:
    key=tuple(sorted(r["members"]))
    if key in seen_mem: continue
    seen_mem.add(key); top3.append(r)
    if len(top3)>=3: break

replay=[]
for ci,r in enumerate(top3):
    daily_by_date={}
    member_rows={}
    for m,w in zip(r["members"],r["weights"]):
        fam,tf,filt,ex,dr=m.split("|")
        om,dm=run_dataset(f"bg{ci}_{tf}",bg[tf],[(fam,tf,filt,ex,dr)])
        dates=pd.factorize(pd.to_datetime(bg[tf].time).dt.date)[1]
        for d,v in zip(dates,dm[0]): daily_by_date[d]=daily_by_date.get(d,0)+w*float(v)
        member_rows[m]={"trades":int(om[0][0]),"pf":pf(om[0][2],om[0][3]),"net":float(om[0][4]),"weight":w}
    ds_sorted=sorted(daily_by_date); dvals=np.array([daily_by_date[d] for d in ds_sorted])
    eq=np.cumsum(dvals); peak=np.maximum.accumulate(np.concatenate([[0],eq]))[1:]
    gw=sum(v["weight"]*0 for v in member_rows.values())
    # combo trade PF: rerun rows gw/gl stored? use member pf/net approx -> recompute below via rows saved
    replay.append({"combo":r,"bitget":{"bars_h1":len(bg_h1),"from":str(bg_h1.time.iloc[0]),"to":str(bg_h1.time.iloc[-1]),
                   "net_daily_sum":float(dvals.sum()),"maxdd_daily":float(np.min(eq-peak)),
                   "open_low_30d":float(np.min(eq[:30])),"members":member_rows}})
    print(f"replay combo{ci+1}: net {dvals.sum():.0f} DD {np.min(eq-peak):.0f} open30 {np.min(eq[:30]):.0f} members {member_rows}",flush=True)

out={"generated":"2026-12-09","caliber":"收线确认/次根开盘/硬止损2ATR/手续费0.36U+点差0.30,组合总敞口=0.02手(权重和=1),成员独立叠加不净额",
     "trials":trials,"candidates":len(ids),"candidate_pool":"mass 17700 过门4674 -> H1/H4无always_in 3726 -> 独立簇727取簇内最优(IS) -> 家族多样上限120",
     "search":"IS only(主样本前70%+长数据前70%); 贪心前向(Top40单体)+随机20000, 2-6成员, 等权/波动率加权",
     "oos_honesty":{"ranked_combos":len(ranked),"long_oos_pf_median_all":float(np.median(oos_pfs)),
                    "share_long_oos_pf_gt1":float((oos_pfs>1).mean()),
                    "is_top30_long_oos_pf_median":float(np.median([r['stats']['long_oos_pf'] for r in top])),
                    "is_top30_main_oos_pf_median":float(np.median([r['stats']['main_oos_pf'] for r in top]))},
     "top30_is":top,"bitget_replay_top3":replay,
     "bitget_range":{"bars_h1":len(bg_h1),"from":str(bg_h1.time.iloc[0]),"to":str(bg_h1.time.iloc[-1]),"side":"buy"}}
json.dump(out,open(f"{HR}/combo-pairing-20261209.json","w"),indent=1,ensure_ascii=False)
print("json saved")
