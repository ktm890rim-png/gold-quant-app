#!/usr/bin/env python3
"""AI 策略调度系统：经验库 + 滚动盲测。
口径：H1 收线确认、次根开盘成交、2xATR 硬止损、手续费0.36U/笔+点差0.30(价格)，
0.02手每点2U。调度：每24根H1一段，段开始时用指纹相似度在经验库(仅含此前段)
中找k=10最近邻，按相似度加权各打法历史段盈亏，选最高分(<=0则空仓)。
"""
import csv, json, math
from datetime import datetime, timezone
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm

DATA_MAIN = "/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261123.csv"
DATA_LONG = "/home/hatch/workspace/mt5-trader/data/XAUUSD_H1.csv"
SEG = 24          # 段长: 24根H1
BURN = 30         # 经验库种子段数
K = 10            # 最近邻
FEE = 0.36        # U/笔 @0.02手
SPREAD = 0.30     # 价格单位, 往返
PT = 2.0          # U/点 @0.02手

def load_m5_resample_h1(path):
    buckets = {}
    with open(path) as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row["time"])
            key = t.replace(minute=0, second=0, microsecond=0)
            o,h,l,c = (float(row[x]) for x in ("open","high","low","close"))
            if key in buckets:
                b = buckets[key]; b[1]=max(b[1],h); b[2]=min(b[2],l); b[3]=c
            else:
                buckets[key] = [o,h,l,c]
    times = sorted(buckets)
    return times, [buckets[t] for t in times]

def load_h1(path):
    times, bars = [], []
    with open(path) as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row["time"])
            if t.tzinfo is None: t = t.replace(tzinfo=timezone.utc)
            times.append(t)
            bars.append([float(row[x]) for x in ("open","high","low","close")])
    return times, bars

def sma(x, n):
    out=[None]*len(x); s=0.0
    for i,v in enumerate(x):
        s+=v
        if i>=n: s-=x[i-n]
        if i>=n-1: out[i]=s/n
    return out

def atr(bars, n=14):
    out=[None]*len(bars); trs=[]
    for i,b in enumerate(bars):
        if i==0: tr=b[1]-b[2]
        else:
            pc=bars[i-1][3]
            tr=max(b[1]-b[2], abs(b[1]-pc), abs(b[2]-pc))
        trs.append(tr)
        if i>=n: out[i]=sum(trs[i-n+1:i+1])/n
    return out

def rsi(close, n=14):
    out=[None]*len(close); gains=[]; losses=[]
    for i in range(1,len(close)):
        d=close[i]-close[i-1]
        gains.append(max(d,0)); losses.append(max(-d,0))
        if i>=n:
            g=sum(gains[-n:])/n; l=sum(losses[-n:])/n
            out[i]=100.0 if l==0 else 100-100/(1+g/l)
    return out

def adx(bars, n=14):
    # 简化ADX(Wilder平滑近似用SMA)
    pdm=[]; mdm=[]; trs=[]
    for i in range(1,len(bars)):
        up=bars[i][1]-bars[i-1][1]; dn=bars[i-1][2]-bars[i][2]
        pdm.append(up if up>dn and up>0 else 0.0)
        mdm.append(dn if dn>up and dn>0 else 0.0)
        pc=bars[i-1][3]
        trs.append(max(bars[i][1]-bars[i][2],abs(bars[i][1]-pc),abs(bars[i][2]-pc)))
    out=[None]*len(bars); dxs=[]
    for i in range(n, len(trs)):
        tr=sum(trs[i-n+1:i+1])
        if tr==0: continue
        pdi=100*sum(pdm[i-n+1:i+1])/tr; mdi=100*sum(mdm[i-n+1:i+1])/tr
        dx=100*abs(pdi-mdi)/(pdi+mdi) if pdi+mdi>0 else 0.0
        dxs.append(dx)
        if len(dxs)>=n: out[i+1]=sum(dxs[-n:])/n
    return out

def ichimoku(bars):
    n=len(bars); ten=[None]*n; kij=[None]*n; sa=[None]*n; sb=[None]*n
    for i in range(n):
        if i>=8: ten[i]=(max(b[1] for b in bars[i-8:i+1])+min(b[2] for b in bars[i-8:i+1]))/2
        if i>=25: kij[i]=(max(b[1] for b in bars[i-25:i+1])+min(b[2] for b in bars[i-25:i+1]))/2
        if ten[i] is not None and kij[i] is not None and i+26<n:
            sa[i+26]=(ten[i]+kij[i])/2
        if i>=51 and i+26<n:
            sb[i+26]=(max(b[1] for b in bars[i-51:i+1])+min(b[2] for b in bars[i-51:i+1]))/2
    return ten,kij,sa,sb

class Market:
    def __init__(self, times, bars):
        self.times=times; self.bars=bars
        self.close=[b[3] for b in bars]
        self.ma50=sma(self.close,50)
        self.atr=atr(bars)
        self.rsi=rsi(self.close)
        self.adx=adx(bars)
        self.ten,self.kij,self.sa,self.sb=ichimoku(bars)
    def cloud(self,i):
        if self.sa[i] is None or self.sb[i] is None: return None
        return min(self.sa[i],self.sb[i]), max(self.sa[i],self.sb[i])
    def cloud_dir(self,i):
        cl=self.cloud(i)
        if cl is None: return 0
        if self.close[i]>cl[1]: return 1
        if self.close[i]<cl[0]: return -1
        return 0

# ---- 打法信号: 返回每根K线收盘时目标方向 -1/0/1 ----
def sig_ma50(m):
    out=[0]*len(m.bars); pos=0
    for i in range(len(m.bars)):
        if m.ma50[i] is None or m.atr[i] is None: continue
        cl=m.cloud(i)
        if cl is None: continue
        c=m.close[i]
        # 入场: 越云>=0.5ATR 且MA50同侧; 宽退出: 只认反向完整信号
        if c>cl[1]+0.5*m.atr[i] and c>m.ma50[i]: pos=1
        elif c<cl[0]-0.5*m.atr[i] and c<m.ma50[i]: pos=-1
        out[i]=pos
    return out

def sig_ts72(m):
    out=[0]*len(m.bars); pos=0
    for i in range(len(m.bars)):
        if i<72 or m.atr[i] is None: continue
        cl=m.cloud(i)
        if cl is None: continue
        mom=m.close[i]-m.close[i-72]; c=m.close[i]
        if mom>0 and c>cl[1]+0.5*m.atr[i]: pos=1
        elif mom<0 and c<cl[0]-0.5*m.atr[i]: pos=-1
        elif (pos==1 and c<cl[0]) or (pos==-1 and c>cl[1]): pos=0
        out[i]=pos
    return out

def sig_ichimoku(m):
    out=[0]*len(m.bars); pos=0
    for i in range(len(m.bars)):
        if m.ten[i] is None or m.kij[i] is None or i<26: continue
        cd=m.cloud_dir(i); tk=1 if m.ten[i]>m.kij[i] else -1 if m.ten[i]<m.kij[i] else 0
        ch=1 if m.close[i]>m.close[i-26] else -1
        if cd!=0 and cd==tk==ch: pos=cd
        elif cd==0 or tk==-pos: pos=0
        # 震荡段禁新入场(ADX<20): 已有仓不强制平
        if pos!=0 and out[i-1]==0 and m.adx[i] is not None and m.adx[i]<20:
            pos=0
        out[i]=pos
    return out

def sig_pa(m):
    # 价格行为顺云: 吞没/针形, 持仓最长24h, 止盈2ATR(引擎内以信号归零近似: 用目标价检查)
    out=[0]*len(m.bars); pos=0; entry_i=-99; entry_px=0.0
    for i in range(1,len(m.bars)):
        if m.atr[i] is None: continue
        o,h,l,c=m.bars[i]; po,ph,pl,pc=m.bars[i-1]
        cd=m.cloud_dir(i)
        sig=0
        rng=h-l
        if rng>0:
            lower=min(o,c)-l; upper=h-max(o,c)
            bull_eng = c>o and pc<po and c>=po and o<=pc
            bear_eng = c<o and pc>po and c<=po and o>=pc
            bull_pin = lower>2*rng/3 and c>o
            bear_pin = upper>2*rng/3 and c<o
            if (bull_eng or bull_pin) and cd==1: sig=1
            if (bear_eng or bear_pin) and cd==-1: sig=-1
        if sig!=0 and pos==0:
            pos=sig; entry_i=i; entry_px=c
        elif pos!=0:
            if i-entry_i>=24 or (c-entry_px)*pos>=2*m.atr[i] or sig==-pos:
                pos=0
        out[i]=pos
    return out

def sig_meanrev(m):
    out=[0]*len(m.bars); pos=0
    for i in range(len(m.bars)):
        if m.rsi[i] is None: continue
        if pos==0:
            if m.rsi[i]<30: pos=1
            elif m.rsi[i]>70: pos=-1
        else:
            if 45<=m.rsi[i]<=55: pos=0
        out[i]=pos
    return out

def sig_breakout(m):
    out=[0]*len(m.bars); pos=0
    for i in range(len(m.bars)):
        if i<48: continue
        hh=max(b[1] for b in m.bars[i-48:i]); ll=min(b[2] for b in m.bars[i-48:i])
        if m.close[i]>hh: pos=1
        elif m.close[i]<ll: pos=-1
        out[i]=pos
    return out

def sig_smc(m):
    # BOS+FVG回踩近似: 收盘破48h高低后, 回踩突破位0.5ATR内顺势入场, 反向BOS退出
    out=[0]*len(m.bars); pos=0; pend=0; level=0.0; pend_i=-99
    for i in range(len(m.bars)):
        if i<48 or m.atr[i] is None: continue
        hh=max(b[1] for b in m.bars[i-48:i]); ll=min(b[2] for b in m.bars[i-48:i])
        c=m.close[i]
        if c>hh: pend,level,pend_i=1,hh,i
        elif c<ll: pend,level,pend_i=-1,ll,i
        if pend!=0 and pos==0 and i>pend_i and abs(c-level)<=0.5*m.atr[i]:
            pos=pend; pend=0
        if i-pend_i>24: pend=0
        if pos==1 and c<ll: pos=0
        if pos==-1 and c>hh: pos=0
        out[i]=pos
    return out

PLAYBOOKS = {
    "trend": None,       # MA50+TS72 各半, 特殊处理
    "ichimoku": sig_ichimoku,
    "price_action": sig_pa,
    "mean_reversion": sig_meanrev,
    "breakout": sig_breakout,
    "smc": sig_smc,
}

def run_trades(m, sig):
    """目标方向信号 -> 交易列表 (入场bar, 出场bar, 方向, 净盈亏U@0.02手)"""
    trades=[]; pos=0; entry_i=None; entry_px=None; stop=None
    n=len(m.bars)
    for i in range(n-1):
        # 盘中止损检查(持仓中)
        if pos!=0:
            h,l=m.bars[i][1],m.bars[i][2]
            hit = (pos==1 and l<=stop) or (pos==-1 and h>=stop)
            if hit:
                pnl=pos*(stop-entry_px)*PT - FEE - SPREAD*PT
                trades.append((entry_i,i,pos,pnl)); pos=0
        target=sig[i]
        if target!=pos:
            nxt_open=m.bars[i+1][0]
            if pos!=0:
                pnl=pos*(nxt_open-entry_px)*PT - FEE - SPREAD*PT
                trades.append((entry_i,i+1,pos,pnl)); pos=0
            if target!=0 and m.atr[i] is not None:
                pos=target; entry_i=i+1; entry_px=nxt_open
                stop=entry_px-pos*2*m.atr[i]
    if pos!=0:
        pnl=pos*(m.bars[-1][3]-entry_px)*PT - FEE - SPREAD*PT
        trades.append((entry_i,n-1,pos,pnl))
    return trades

def fingerprint(m, i):
    """段开始时点i(该段第一根之前最后一根已收线)的指纹, 只用已知信息"""
    c=m.close[i]; a=m.atr[i] or 1.0
    cl=m.cloud(i)
    cloud_pos = m.cloud_dir(i)
    cloud_thick = (cl[1]-cl[0])/a if cl else 0.0
    dist_cloud = 0.0
    if cl:
        dist_cloud = (c-cl[1])/a if c>cl[1] else (c-cl[0])/a if c<cl[0] else 0.0
    atr_hist=[x for x in m.atr[max(0,i-500):i+1] if x]
    atr_pct = sum(1 for x in atr_hist if x<=a)/len(atr_hist) if atr_hist else 0.5
    ma_slope = 0.0
    if m.ma50[i] and i>=24 and m.ma50[i-24]:
        ma_slope=(m.ma50[i]-m.ma50[i-24])/a
    mom72=(c-m.close[i-72])/a if i>=72 else 0.0
    mom24=(c-m.close[i-24])/a if i>=24 else 0.0
    rng48=0.0
    if i>=48:
        hh=max(b[1] for b in m.bars[i-48:i]); ll=min(b[2] for b in m.bars[i-48:i])
        rng48=(c-ll)/(hh-ll) if hh>ll else 0.5
    return {
        "cloud_dir": cloud_pos,
        "cloud_thick_atr": round(cloud_thick,3),
        "dist_cloud_atr": round(dist_cloud,3),
        "adx": round(m.adx[i] or 0.0,1),
        "atr_pct": round(atr_pct,3),
        "rsi": round(m.rsi[i] or 50.0,1),
        "ma_slope_atr": round(ma_slope,3),
        "mom72_atr": round(mom72,3),
        "mom24_atr": round(mom24,3),
        "range_pos48": round(rng48,3),
        "hour_utc": m.times[i].hour,
    }

FEATS=["cloud_dir","cloud_thick_atr","dist_cloud_atr","adx","atr_pct","rsi",
       "ma_slope_atr","mom72_atr","mom24_atr","range_pos48"]

def build_segments(m):
    """切段并计算每段各打法盈亏(按入场bar归段)"""
    sigs={}
    ma_trades=run_trades(m,sig_ma50(m)); ts_trades=run_trades(m,sig_ts72(m))
    module_trades={"ma50":ma_trades,"ts72":ts_trades}
    for name,fn in PLAYBOOKS.items():
        if fn: module_trades[name]=run_trades(m,fn(m))
    # trend打法=MA/TS各半; 三轮组合同; 元策略3=四模块各1/4
    n=len(m.bars)
    seg_starts=list(range(120, n-SEG, SEG))
    segments=[]
    for s in seg_starts:
        e=s+SEG
        def seg_pnl(trades): return sum(p for (ei,xi,d,p) in trades if s<=ei<e)
        pnl={}
        pnl["trend"]=0.5*seg_pnl(ma_trades)+0.5*seg_pnl(ts_trades)
        for name in PLAYBOOKS:
            if name!="trend": pnl[name]=seg_pnl(module_trades[name])
        pnl["cash"]=0.0
        pnl["_round3"]=pnl["trend"]
        pnl["_meta3"]=0.25*(seg_pnl(ma_trades)+seg_pnl(ts_trades)
                            +seg_pnl(module_trades["price_action"])
                            +seg_pnl(module_trades["ichimoku"]))
        counts={name:sum(1 for (ei,xi,d,p) in module_trades.get(name,[]) if s<=ei<e)
                 for name in module_trades}
        segments.append({
            "start_bar":s,"end_bar":e,
            "start_time":m.times[s].isoformat(),
            "fingerprint":fingerprint(m,s-1),
            "pnl":pnl,"trade_counts":counts,
        })
    return segments, module_trades

def dispatch(segments):
    """滚动盲测: 经验库只含此前段"""
    choices=[]; equity=[]; cum=0.0
    correct=0; total=0; regret=0.0; cash_choices=0; cash_good=0
    for idx,seg in enumerate(segments):
        if idx<BURN:
            continue
        lib=segments[:idx]
        # 标准化(只用库内统计)
        means={}; stds={}
        for f in FEATS:
            vals=[x["fingerprint"][f] for x in lib]
            mu=sum(vals)/len(vals); means[f]=mu
            var=sum((v-mu)**2 for v in vals)/len(vals)
            stds[f]=math.sqrt(var) or 1.0
        fp=seg["fingerprint"]
        dists=[]
        for x in lib:
            d=math.sqrt(sum(((fp[f]-x["fingerprint"][f])/stds[f])**2 for f in FEATS))
            dists.append((d,x))
        dists.sort(key=lambda t:t[0])
        neigh=dists[:K]
        scores={}
        for name in list(PLAYBOOKS)+["cash"]:
            num=sum(x["pnl"][name]/(1+d) for d,x in neigh)
            den=sum(1/(1+d) for d,x in neigh)
            scores[name]=num/den
        choice=max(scores,key=scores.get)
        if scores[choice]<=0: choice="cash"
        realized=seg["pnl"][choice]
        best_name=max((k for k in seg["pnl"] if not k.startswith("_")),
                      key=lambda k:seg["pnl"][k])
        best=seg["pnl"][best_name]
        total+=1; regret+=best-realized
        if choice==best_name: correct+=1
        if choice=="cash":
            cash_choices+=1
            if best<=0: cash_good+=1
        cum+=realized
        choices.append({"seg":idx,"time":seg["start_time"],"choice":choice,
                        "score":round(scores[choice],1),"realized":round(realized,1),
                        "best":best_name,"best_pnl":round(best,1),
                        "neighbors":[x["start_time"] for d,x in neigh[:3]]})
        equity.append((seg["start_time"],cum))
    stats={"segments_tested":total,"correct":correct,
           "accuracy":round(correct/total,3) if total else 0,
           "avg_regret_U":round(regret/total,1) if total else 0,
           "cash_choices":cash_choices,"cash_good":cash_good}
    return choices,equity,stats

def seg_series_stats(segments, key, from_idx=BURN):
    vals=[s["pnl"][key] for s in segments[from_idx:]]
    wins=sum(v for v in vals if v>0); losses=-sum(v for v in vals if v<0)
    cum=0; peak=0; maxdd=0; curve=[]
    for v in vals:
        cum+=v; peak=max(peak,cum); maxdd=min(maxdd,cum-peak); curve.append(cum)
    # 月度
    monthly={}
    for s,v in zip(segments[from_idx:],vals):
        monthly[s["start_time"][:7]]=monthly.get(s["start_time"][:7],0)+v
    return {"net":round(sum(vals),1),
            "pf":round(wins/losses,2) if losses>0 else None,
            "maxdd":round(maxdd,1),
            "worst_month":round(min(monthly.values()),1) if monthly else None,
            "curve":curve}

def main():
    times,bars=load_m5_resample_h1(DATA_MAIN)
    m=Market(times,bars)
    segments,module_trades=build_segments(m)
    choices,equity,dstats=dispatch(segments)
    # 对照: 盲测期同段
    disp_vals=[c["realized"] for c in choices]
    wins=sum(v for v in disp_vals if v>0); losses=-sum(v for v in disp_vals if v<0)
    cum=0;peak=0;maxdd=0
    for v in disp_vals:
        cum+=v;peak=max(peak,cum);maxdd=min(maxdd,cum-peak)
    monthly={}
    for c in choices: monthly[c["time"][:7]]=monthly.get(c["time"][:7],0)+c["realized"]
    disp_stats={"net":round(sum(disp_vals),1),
                "pf":round(wins/losses,2) if losses>0 else None,
                "maxdd":round(maxdd,1),
                "worst_month":round(min(monthly.values()),1),
                "opening30d_low":round(min([sum(disp_vals[:i+1]) for i in range(min(30,len(disp_vals)))]),1)}
    r3=seg_series_stats(segments,"_round3")
    meta=seg_series_stats(segments,"_meta3")
    oracle_vals=[max(v for k,v in s["pnl"].items() if not k.startswith("_"))
                 for s in segments[BURN:]]
    # 长数据
    lt,lb=load_h1(DATA_LONG)
    lm=Market(lt,lb)
    lsegments,_=build_segments(lm)
    lchoices,lequity,ldstats=dispatch(lsegments)
    ldisp=[c["realized"] for c in lchoices]
    lw=sum(v for v in ldisp if v>0); ll=-sum(v for v in ldisp if v<0)
    cum=0;peak=0;lmaxdd=0
    for v in ldisp:
        cum+=v;peak=max(peak,cum);lmaxdd=min(lmaxdd,cum-peak)
    ldisp_stats={"net":round(sum(ldisp),1),"pf":round(lw/ll,2) if ll>0 else None,
                 "maxdd":round(lmaxdd,1)}
    lr3=seg_series_stats(lsegments,"_round3")
    lmeta=seg_series_stats(lsegments,"_meta3")

    # 经验库结构化文件(全段, 供AI检索; 盲测时滚动截断)
    lib_out=[]
    for s in segments:
        pnl={k:round(v,1) for k,v in s["pnl"].items() if not k.startswith("_")}
        best=max(pnl,key=pnl.get)
        lib_out.append({"start_time":s["start_time"],"fingerprint":s["fingerprint"],
                        "pnl_by_playbook_U":pnl,"best_playbook":best,
                        "trade_counts":s["trade_counts"]})
    with open("/home/hatch/workspace/gold-quant-app/hunter-reports/experience-library-20261209.json","w") as f:
        json.dump({"segment_hours":SEG,"features":FEATS,"segments":lib_out},f,ensure_ascii=False,indent=1)

    result={"main_segments":len(segments),"dispatch_stats":dstats,
            "dispatch":disp_stats,
            "round3":{k:v for k,v in r3.items() if k!="curve"},
            "meta3":{k:v for k,v in meta.items() if k!="curve"},
            "oracle_net":round(sum(oracle_vals),1),
            "long_segments":len(lsegments),"long_dispatch_stats":ldstats,
            "long_dispatch":ldisp_stats,
            "long_round3":{k:v for k,v in lr3.items() if k!="curve"},
            "long_meta3":{k:v for k,v in lmeta.items() if k!="curve"},
            "choices":choices}
    with open("/tmp/ai_dispatch_result.json","w") as f:
        json.dump(result,f,ensure_ascii=False,indent=1)
    print(json.dumps({k:v for k,v in result.items() if k!="choices"},ensure_ascii=False,indent=1))
    from collections import Counter
    print("choice dist:",Counter(c["choice"] for c in choices))
    print("long choice dist:",Counter(c["choice"] for c in lchoices))

    # 曲线图
    for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
               "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
        try:
            fm.fontManager.addfont(fp); plt.rcParams["font.family"]=fm.FontProperties(fname=fp).get_name(); break
        except Exception: pass
    fig,axes=plt.subplots(2,1,figsize=(12,8),facecolor="#0a0e14")
    for ax in axes:
        ax.set_facecolor("#0a0e14"); ax.tick_params(colors="#c9d1d9")
        for sp in ax.spines.values(): sp.set_color("#30363d")
        ax.grid(color="#21262d",linewidth=0.5)
    x=list(range(len(disp_vals)))
    dc=[];c=0
    for v in disp_vals: c+=v; dc.append(c)
    axes[0].plot(x,dc,color="#00e5ff",lw=2,label=f"AI调度盲测 PF{disp_stats['pf']} 净{disp_stats['net']}U")
    axes[0].plot(x,r3["curve"],color="#b388ff",lw=1.6,label=f"三轮组合 PF{r3['pf']} 净{r3['net']}U")
    axes[0].plot(x,meta["curve"],color="#69f0ae",lw=1.6,label=f"元策略3 PF{meta['pf']} 净{meta['net']}U")
    axes[0].axhline(0,color="#8b949e",lw=0.8)
    axes[0].set_title("主样本盲测期累计盈亏 (各0.01手等效, 段=24h)",color="#e6edf3")
    axes[0].legend(facecolor="#0d1117",labelcolor="#c9d1d9",fontsize=9)
    axes[0].set_ylabel("U",color="#c9d1d9")
    lx=list(range(len(ldisp))); lc=[];c=0
    for v in ldisp: c+=v; lc.append(c)
    axes[1].plot(lx,lc,color="#00e5ff",lw=2,label=f"AI调度盲测 PF{ldisp_stats['pf']} 净{ldisp_stats['net']}U")
    axes[1].plot(lx,lr3["curve"],color="#b388ff",lw=1.4,label=f"三轮组合 PF{lr3['pf']} 净{lr3['net']}U")
    axes[1].plot(lx,lmeta["curve"],color="#69f0ae",lw=1.4,label=f"元策略3 PF{lmeta['pf']} 净{lmeta['net']}U")
    axes[1].axhline(0,color="#8b949e",lw=0.8)
    axes[1].set_title("长数据(2024-10→2026-10)盲测期累计盈亏",color="#e6edf3")
    axes[1].legend(facecolor="#0d1117",labelcolor="#c9d1d9",fontsize=9)
    axes[1].set_ylabel("U",color="#c9d1d9"); axes[1].set_xlabel("段序号(每段24h)",color="#c9d1d9")
    plt.tight_layout()
    plt.savefig("/home/hatch/workspace/your_files/ai-dispatch-curves.png",dpi=130,facecolor="#0a0e14")
    print("saved chart + library json")

if __name__=="__main__":
    main()
