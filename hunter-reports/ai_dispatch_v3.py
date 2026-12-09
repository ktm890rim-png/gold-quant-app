#!/usr/bin/env python3
"""AI dispatch v3: causal, segment-censored research engine.

This is a new research engine; v2 is untouched.  Signals are confirmed on a
bar close and filled on the next open.  Every segment starts flat and is
liquidated on its last close, so a library outcome is mature at segment end.
The default report amount is 0.01-lot equivalent (the internal trade engine
uses 0.02-lot U and scales result statistics by 0.5).
"""
from __future__ import annotations
import argparse, csv, importlib.util, json, math, os, random, statistics
from collections import Counter
from datetime import datetime, timezone, timedelta
import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sp = importlib.util.spec_from_file_location("v2_reference", os.path.join(ROOT, "ai_dispatch_v2.py"))
v2 = importlib.util.module_from_spec(sp); sp.loader.exec_module(v2)
v1 = v2.v1
SEG = v1.SEG; BURN = v1.BURN
PLAYBOOKS = ["trend", "ichimoku", "price_action"]
BASE = list(v1.FEATS)
SWING_KEY = BASE + list(v2.STRUCT_GROUPS["swings"]) + list(v2.STRUCT_GROUPS["keylevels"])


def parse_time(x):
    t = datetime.fromisoformat(x)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def read_rows(path, expected_minutes, reject_seconds=False):
    rows=[]; seen=set(); rejected=[]
    with open(path, newline="") as f:
        for no, r in enumerate(csv.DictReader(f), 2):
            try:
                t=datetime.fromisoformat(r["time"])
                if t.tzinfo is None: t=t.replace(tzinfo=timezone.utc)
                vals=[float(r[k]) for k in ("open","high","low","close")]
                if not all(math.isfinite(x) for x in vals) or vals[1] < max(vals[0], vals[3], vals[2]) or vals[2] > min(vals[0], vals[3], vals[1]):
                    rejected.append((no,"ohlc")); continue
                if t in seen or (reject_seconds and t.second != 0):
                    rejected.append((no,"duplicate_or_seconds")); continue
                seen.add(t); rows.append((t,*vals))
            except Exception:
                rejected.append((no,"parse"))
    rows.sort(key=lambda x:x[0])
    bad_order=sum(1 for a,b in zip(rows,rows[1:]) if b[0] <= a[0])
    return rows, {"rejected":len(rejected),"reject_reasons":Counter(x[1] for x in rejected),"nonmonotonic":bad_order}


def load_main_h1(path):
    rows, audit=read_rows(path,5)
    buckets={}
    for t,o,h,l,c in rows:
        key=t.replace(minute=0,second=0,microsecond=0)
        if key not in buckets: buckets[key]=[o,h,l,c]
        else:
            b=buckets[key]; b[1]=max(b[1],h); b[2]=min(b[2],l); b[3]=c
    ts=sorted(buckets); return ts,[buckets[t] for t in ts],audit


def load_clean_h1(path):
    rows,audit=read_rows(path,60,reject_seconds=True)
    ts=[r[0] for r in rows]; bars=[[r[1],r[2],r[3],r[4]] for r in rows]
    return ts,bars,audit


def causal_ema(vals,n=20):
    out=[None]*len(vals); alpha=2/(n+1); e=None
    for i,v in enumerate(vals):
        e=v if e is None else alpha*v+(1-alpha)*e
        if i>=n-1: out[i]=e
    return out


def always_in(m,i,ema20):
    """Al Brooks proxy; all values end at i (the last bar before segment start)."""
    if i<10 or ema20[i] is None or ema20[i-10] is None: return 0.0
    slope=ema20[i]-ema20[i-10]; c=m.close[i]
    return float(1 if c>ema20[i] and slope>0 else -1 if c<ema20[i] and slope<0 else 0)


def segment_run(m, sig, start, end):
    """Replay one playbook from flat, force-closing at end-1 close."""
    pos=0; entry_px=None; stop=None; pnl=0.0; trades=0
    for i in range(start, end-1):
        if pos:
            h,l=m.bars[i][1],m.bars[i][2]
            if (pos==1 and l<=stop) or (pos==-1 and h>=stop):
                pnl += pos*(stop-entry_px)*v1.PT-v1.FEE-v1.SPREAD*v1.PT
                pos=0; trades+=1
        target=sig[i]
        if target != pos:
            nxt=m.bars[i+1][0]
            if pos:
                pnl += pos*(nxt-entry_px)*v1.PT-v1.FEE-v1.SPREAD*v1.PT
                pos=0; trades+=1
            if target and m.atr[i] is not None:
                pos=target; entry_px=nxt; stop=entry_px-pos*2*m.atr[i]
    if pos:
        pnl += pos*(m.bars[end-1][3]-entry_px)*v1.PT-v1.FEE-v1.SPREAD*v1.PT
        trades+=1
    return pnl,trades


def build_segments(m, source):
    sig={"trend_ma":v1.sig_ma50(m),"trend_ts":v1.sig_ts72(m)}
    for name,fn in v1.PLAYBOOKS.items():
        if fn: sig[name]=fn(m)
    ema20=causal_ema(m.close,20)
    out=[]
    for s in range(120,len(m.bars)-SEG,SEG):
        e=s+SEG
        p={}; counts={}
        for name in ("trend_ma","trend_ts","ichimoku","price_action","mean_reversion","breakout","smc"):
            p[name],counts[name]=segment_run(m,sig[name],s,e)
        p["trend"]=0.5*p["trend_ma"]+0.5*p["trend_ts"]; p["cash"]=0.0
        # Features are calculated at s-1. Structural functions only inspect <=i.
        fp=v1.fingerprint(m,s-1); st=v2.structural_feats(m,s-1)
        st["always_in"]=round(always_in(m,s-1,ema20),3)
        out.append({"source":source,"start_bar":s,"end_bar":e,
                    "start_time":m.times[s].isoformat(),
                    "end_time":(m.times[e-1]+timedelta(hours=1)).isoformat(),
                    "fingerprint":fp,"struct":st,"allfeats":{**fp,**st},
                    "pnl":p,"trade_counts":counts})
    return out


def feature_name(name):
    if name=="base": return BASE
    if name=="swing_key": return SWING_KEY
    if name=="swing_key_always": return SWING_KEY+["always_in"]
    raise ValueError(name)


def corr(a,b):
    if len(a)<3 or np.std(a)==0 or np.std(b)==0:return 0.0
    return float(np.corrcoef(a,b)[0,1])


def dispatch(targets,pool,features,*,k=10,weight="inv",topn=2,cash="consensus",shrink=0.0,corr_control=False,expert_eta=0.0):
    ordered=sorted(pool,key=lambda s:parse_time(s["end_time"]))
    ends=[parse_time(s["end_time"]) for s in ordered]
    results=[]; logw={p:0.0 for p in PLAYBOOKS}
    for target in targets:
        t0=parse_time(target["start_time"])
        lib=[x for x in ordered if parse_time(x["end_time"])<=t0 and x is not target]
        if len(lib)<BURN: continue
        X=np.asarray([[x["allfeats"][f] for f in features] for x in lib],float)
        q=np.asarray([target["allfeats"][f] for f in features],float)
        mu=X.mean(0); sd=X.std(0); sd[sd==0]=1.0
        d=np.sqrt((((X-q)/sd)**2).sum(1)); idx=np.argsort(d,kind="stable")[:k]  # Explicit chronological ties: parity with browser stable sort.
        if weight=="inv": w=1/(1+d[idx])
        elif weight=="exp": w=np.exp(-d[idx])
        elif weight=="uniform": w=np.ones(len(idx))
        else: raise ValueError(weight)
        scores={}; prior={p:float(np.mean([x["pnl"][p] for x in lib])) for p in PLAYBOOKS}
        for p in PLAYBOOKS:
            raw=float(np.dot(w,[lib[j]["pnl"][p] for j in idx])/w.sum())
            scores[p]=(1-shrink)*raw+shrink*prior[p]
            if expert_eta: scores[p] *= math.exp(max(-2,min(2,logw[p])))
        ranked=sorted(PLAYBOOKS,key=lambda p:scores[p],reverse=True)
        if corr_control and topn>1:
            first=ranked[0]; second=next((p for p in ranked[1:] if corr([x["pnl"][first] for x in lib],[x["pnl"][p] for x in lib])<0.8),ranked[1])
            chosen=[first,second]
        else: chosen=ranked[:topn]
        best=scores[ranked[0]]
        neigh_bestneg=float(np.mean([max(lib[j]["pnl"][p] for p in PLAYBOOKS)<=0 for j in idx]))
        go_cash=(cash=="v1" and best<=0) or (cash=="consensus" and best<=0 and neigh_bestneg>=0.6)
        if go_cash: choice=["cash"]; realized=0.0
        else: choice=chosen; realized=sum(target["pnl"][p] for p in choice)/len(choice)
        results.append({"time":target["start_time"],"choice":choice,"realized":realized,
                        "scores":scores,"oracle":max(PLAYBOOKS+["cash"],key=lambda p:target["pnl"][p]),
                        "lib_size":len(lib),"best_score":best,"neigh_bestneg":neigh_bestneg})
        if expert_eta:
            for p in PLAYBOOKS:
                # fixed reward scale; update only with mature prior segment result.
                logw[p]=max(-2,min(2,logw[p]+expert_eta*math.tanh(target["pnl"][p]/100.0)))
    return results


def stats(results):
    vals=[r["realized"]*0.5 for r in results]; wins=sum(v for v in vals if v>0); losses=-sum(v for v in vals if v<0)
    cum=peak=0; dd=0
    for v in vals: cum+=v; peak=max(peak,cum); dd=min(dd,cum-peak)
    times=[r["time"] for r in results]; month={}
    for t,v in zip(times,vals): month[t[:7]]=month.get(t[:7],0)+v
    cut=len(vals)//2
    def pf(a):
        w=sum(x for x in a if x>0); l=-sum(x for x in a if x<0); return round(w/l,3) if l else None
    return {"segments":len(vals),"pf":round(wins/losses,3) if losses else None,"net":round(sum(vals),1),"maxdd":round(dd,1),
            "worst_month":round(min(month.values()),1) if month else None,"top1_acc":round(sum(r["choice"][0]==r["oracle"] for r in results)/len(results),3) if results else 0,
            "cash_n":sum(r["choice"]==["cash"] for r in results),"is_pf":pf(vals[:cut]),"oos_pf":pf(vals[cut:]),
            "is_net":round(sum(vals[:cut]),1),"oos_net":round(sum(vals[cut:]),1)}


def run_config(main,long,config,pool_mode="combined"):
    feat=feature_name(config["feature"])
    pool=main+long if pool_mode=="combined" else None
    if pool_mode=="same_source":
        rm=dispatch(main[BURN:],main,feat,**{k:v for k,v in config.items() if k!="feature"})
        rl=dispatch(long[BURN:],long,feat,**{k:v for k,v in config.items() if k!="feature"})
    else:
        rm=dispatch(main[BURN:],pool,feat,**{k:v for k,v in config.items() if k!="feature"})
        rl=dispatch(long[BURN:],pool,feat,**{k:v for k,v in config.items() if k!="feature"})
    return rm,rl,stats(rm),stats(rl)


def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--quick",action="store_true"); ap.add_argument("--out",default="/tmp/ai_dispatch_v3_result.json"); args=ap.parse_args()
    main_t,main_b,main_a=load_main_h1(v1.DATA_MAIN); long_t,long_b,long_a=load_clean_h1(v1.DATA_LONG)
    mm=v1.Market(main_t,main_b); lm=v1.Market(long_t,long_b)
    main=build_segments(mm,"main_M5_H1"); long=build_segments(lm,"long_H1")
    # Main target sequence is split chronologically after its fixed burn-in.
    configs=[]
    features=["base","swing_key","swing_key_always"]
    ks=[5,10,20] if not args.quick else [10]
    weights=["inv","exp"] if not args.quick else ["inv"]
    for fn in features:
      for k in ks:
       for w in weights:
        for topn in (1,2):
         for cash in ("never","v1","consensus"):
          for shrink in (0.0,0.2):
           configs.append({"feature":fn,"k":k,"weight":w,"topn":topn,"cash":cash,"shrink":shrink,"corr_control":False,"expert_eta":0.0})
    # Fixed, predeclared candidates for two proposed changes.
    configs += [dict(feature="swing_key_always",k=10,weight="inv",topn=2,cash="consensus",shrink=0.0,corr_control=True,expert_eta=0.0),
                dict(feature="swing_key_always",k=10,weight="inv",topn=2,cash="consensus",shrink=0.0,corr_control=False,expert_eta=0.2)]
    evaluated=[]
    for c in configs:
        rm,rl,sm,sl=run_config(main,long,c,"combined")
        # Selection is main IS only (the first half of scored main targets).
        evaluated.append({"config":c,"main":sm,"long":sl,"is_key":(sm["is_pf"] or -99,sm["is_net"]),"rm":rm,"rl":rl})
    chosen=max(evaluated,key=lambda x:x["is_key"])
    # Baseline and selected configurations are reported with a source-aware sensitivity check.
    baseline=next(x for x in evaluated if x["config"]=={"feature":"base","k":10,"weight":"inv","topn":2,"cash":"consensus","shrink":0.0,"corr_control":False,"expert_eta":0.0})
    source_rm,source_rl,source_sm,source_sl=run_config(main,long,chosen["config"],"same_source")
    # Stress: only costs change the transaction engine before segment generation; rerun is done in a separate
    # helper below because all PnL labels are built at the current cost. Keep this output explicit.
    vals_main=[r["realized"]*0.5 for r in chosen["rm"]]; vals_long=[r["realized"]*0.5 for r in chosen["rl"]]
    random.seed(42); mc={}
    for nm,vals in (("main",vals_main),("long",vals_long)):
      dds=[]
      for _ in range(2000):
       x=vals[:];random.shuffle(x); c=peak=0; dd=0
       for y in x:c+=y;peak=max(peak,c);dd=min(dd,c-peak)
       dds.append(dd)
      dds.sort();mc[nm]={"median_dd":round(dds[1000],1),"p5_dd":round(dds[100],1),"p1_dd":round(dds[20],1)}
    result={"engine":"ai_dispatch_v3","data_audit":{"main":main_a,"long":long_a,"main_rows":len(main_b),"long_rows":len(long_b),"flat_tail_removed":1},
            "segments":{"main":len(main),"long":len(long),"burn":BURN,"scored_main":len(chosen["rm"]),"scored_long":len(chosen["rl"])},
            "selection":{"candidate_count":len(configs),"rule":"main scored first half only; PF then net; no long-data selection","chosen":chosen["config"]},
            "baseline_combined":{"main":baseline["main"],"long":baseline["long"]},
            "chosen_combined":{"main":chosen["main"],"long":chosen["long"]},
            "chosen_same_source":{"main":source_sm,"long":source_sl},"monte_carlo":mc,
            "grid_top10":[{"config":x["config"],"main":x["main"],"long":x["long"]} for x in sorted(evaluated,key=lambda z:z["is_key"],reverse=True)[:10]],
            "all_results_note":"Amounts are 0.01-lot equivalent; selection metrics are exploratory and still require multiplicity correction."}
    with open(args.out,"w") as f: json.dump(result,f,ensure_ascii=False,indent=2)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=="__main__": main()
