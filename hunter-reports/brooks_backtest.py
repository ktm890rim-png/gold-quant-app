#!/usr/bin/env python3
"""阿布(Al Brooks)价格行为六打法量化回测。规则独立重写,概念源于公开资料。
口径: 信号K收线确认 -> 信号K外一跳 stop 入场(有效3根) -> 止损信号K/结构外一跳,
目标2R(区间反打取中线磁铁), 同bar双触按止损先行(保守), 硬止损必带。
成本: 手续费0.36U/笔 + 点差0.30价格往返, 0.02手每点2U。"""
import csv, json, math
from datetime import datetime, timezone

DATA_MAIN="/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261123.csv"
DATA_LONG="/home/hatch/workspace/mt5-trader/data/XAUUSD_H1.csv"
FEE=0.36; SPREAD=0.30; PT=2.0; TICK=0.05

def load_m5_resample(path,minutes):
    buckets={}
    with open(path) as f:
        for row in csv.DictReader(f):
            t=datetime.fromisoformat(row["time"])
            if t.tzinfo is None: t=t.replace(tzinfo=timezone.utc)
            key=t.replace(minute=(t.minute//minutes)*minutes,second=0,microsecond=0)
            o,h,l,c=(float(row[x]) for x in ("open","high","low","close"))
            if key in buckets:
                b=buckets[key]; b[1]=max(b[1],h); b[2]=min(b[2],l); b[3]=c
            else: buckets[key]=[o,h,l,c]
    ts=sorted(buckets); return ts,[buckets[t] for t in ts]

def load_h1(path):
    times,bars=[],[]
    with open(path) as f:
        for row in csv.DictReader(f):
            t=datetime.fromisoformat(row["time"])
            if t.tzinfo is None: t=t.replace(tzinfo=timezone.utc)
            times.append(t); bars.append([float(row[x]) for x in ("open","high","low","close")])
    return times,bars

def ema(x,n):
    out=[None]*len(x); k=2/(n+1); e=None
    for i,v in enumerate(x):
        e=v if e is None else v*k+e*(1-k)
        if i>=n-1: out[i]=e
    return out

def atr(bars,n=14):
    out=[None]*len(bars); trs=[]
    for i,b in enumerate(bars):
        tr=b[1]-b[2] if i==0 else max(b[1]-b[2],abs(b[1]-bars[i-1][3]),abs(b[2]-bars[i-1][3]))
        trs.append(tr)
        if i>=n: out[i]=sum(trs[i-n+1:i+1])/n
    return out

def adx(bars,n=14):
    pdm=[];mdm=[];trs=[]
    for i in range(1,len(bars)):
        up=bars[i][1]-bars[i-1][1]; dn=bars[i-1][2]-bars[i][2]
        pdm.append(up if up>dn and up>0 else 0.0)
        mdm.append(dn if dn>up and dn>0 else 0.0)
        pc=bars[i-1][3]
        trs.append(max(bars[i][1]-bars[i][2],abs(bars[i][1]-pc),abs(bars[i][2]-pc)))
    out=[None]*len(bars); dxs=[]
    for i in range(n,len(trs)):
        tr=sum(trs[i-n+1:i+1])
        if tr==0: continue
        pdi=100*sum(pdm[i-n+1:i+1])/tr; mdi=100*sum(mdm[i-n+1:i+1])/tr
        dxs.append(100*abs(pdi-mdi)/(pdi+mdi) if pdi+mdi>0 else 0.0)
        if len(dxs)>=n: out[i+1]=sum(dxs[-n:])/n
    return out

def ichimoku(bars):
    n=len(bars); sa=[None]*n; sb=[None]*n; ten=[None]*n; kij=[None]*n
    for i in range(n):
        if i>=8: ten[i]=(max(b[1] for b in bars[i-8:i+1])+min(b[2] for b in bars[i-8:i+1]))/2
        if i>=25: kij[i]=(max(b[1] for b in bars[i-25:i+1])+min(b[2] for b in bars[i-25:i+1]))/2
        if ten[i] is not None and kij[i] is not None and i+26<n: sa[i+26]=(ten[i]+kij[i])/2
        if i>=51 and i+26<n: sb[i+26]=(max(b[1] for b in bars[i-51:i+1])+min(b[2] for b in bars[i-51:i+1]))/2
    return sa,sb

class M:
    def __init__(self,times,bars):
        self.times=times; self.bars=bars; self.close=[b[3] for b in bars]
        self.ema20=ema(self.close,20); self.atr=atr(bars); self.adx=adx(bars)
        self.sa,self.sb=ichimoku(bars)
    def cloud_dir(self,i):
        if self.sa[i] is None or self.sb[i] is None: return 0
        lo,hi=min(self.sa[i],self.sb[i]),max(self.sa[i],self.sb[i])
        return 1 if self.close[i]>hi else -1 if self.close[i]<lo else 0

def bull_bar(b):  # 强多头信号K: 阳线且收盘在上部60%
    rng=b[1]-b[2]
    return rng>0 and b[3]>b[0] and (b[3]-b[2])/rng>=0.6
def bear_bar(b):
    rng=b[1]-b[2]
    return rng>0 and b[3]<b[0] and (b[1]-b[3])/rng>=0.6

def swings_upto(m,i,look=120):
    """2根分形摆动点, 只用<=i的数据(确认滞后2根)"""
    out=[]
    for j in range(max(2,i-look),i-1):
        h,l=m.bars[j][1],m.bars[j][2]
        if h>m.bars[j-1][1] and h>m.bars[j-2][1] and h>=m.bars[j+1][1] and h>=m.bars[j+2][1]:
            out.append((j,h,'H'))
        if l<m.bars[j-1][2] and l<m.bars[j-2][2] and l<=m.bars[j+1][2] and l<=m.bars[j+2][2]:
            out.append((j,l,'L'))
    return out

# ---------- 六打法信号: 返回 [(bar_i, dir, stop_px, target_px或None)] ----------
def sig_h2l2(m):
    out=[]; n=len(m.bars)
    # 多头 H2
    in_pb=False; cnt=0; attempted=False; pb_low=None; start=0
    for i in range(60,n):
        if m.ema20[i] is None or m.atr[i] is None: continue
        b,p=m.bars[i],m.bars[i-1]
        if not in_pb:
            if m.close[i]>m.ema20[i] and b[2]<p[2]:
                in_pb=True; cnt=0; attempted=False; pb_low=b[2]; start=i
        else:
            if m.close[i]<m.ema20[i]-0.5*m.atr[i] or i-start>40:
                in_pb=False; continue
            if b[2]<pb_low:
                pb_low=b[2]; attempted=False
            elif b[1]>p[1] and not attempted:
                cnt+=1; attempted=True
                if cnt>=2 and bull_bar(b):
                    out.append((i,1,b[2]-TICK,None)); in_pb=False
    # 空头 L2
    in_pb=False; cnt=0; attempted=False; pb_high=None; start=0
    for i in range(60,n):
        if m.ema20[i] is None or m.atr[i] is None: continue
        b,p=m.bars[i],m.bars[i-1]
        if not in_pb:
            if m.close[i]<m.ema20[i] and b[1]>p[1]:
                in_pb=True; cnt=0; attempted=False; pb_high=b[1]; start=i
        else:
            if m.close[i]>m.ema20[i]+0.5*m.atr[i] or i-start>40:
                in_pb=False; continue
            if b[1]>pb_high:
                pb_high=b[1]; attempted=False
            elif b[2]<p[2] and not attempted:
                cnt+=1; attempted=True
                if cnt>=2 and bear_bar(b):
                    out.append((i,-1,b[1]+TICK,None)); in_pb=False
    return sorted(out)

def sig_wedge(m):
    out=[]; used=set()
    for i in range(80,len(m.bars)):
        if m.atr[i] is None: continue
        sw=swings_upto(m,i)
        highs=[s for s in sw if s[2]=='H']; lows=[s for s in sw if s[2]=='L']
        b=m.bars[i]
        if len(highs)>=3:
            (i1,h1,_),(i2,h2,_),(i3,h3,_)=highs[-3:]
            if h3>h2>h1 and (h3-h2)<(h2-h1) and i3-i1<=70 and i-i3<=6 and i3 not in used:
                if abs(m.close[i]-h3)<=1.2*m.atr[i] and bear_bar(b) and m.close[i]>m.ema20[i]:
                    out.append((i,-1,h3+TICK,None)); used.add(i3)
        if len(lows)>=3:
            (i1,l1,_),(i2,l2,_),(i3,l3,_)=lows[-3:]
            if l3<l2<l1 and (l2-l3)<(l1-l2) and i3-i1<=70 and i-i3<=6 and ('L',i3) not in used:
                if abs(m.close[i]-l3)<=1.2*m.atr[i] and bull_bar(b) and m.close[i]<m.ema20[i]:
                    out.append((i,1,l3-TICK,None)); used.add(('L',i3))
    return out

def sig_failed_breakout(m):
    out=[]; n=len(m.bars); W=40
    hi=[None]*n; lo=[None]*n
    for i in range(W,n):
        hi[i]=max(b[1] for b in m.bars[i-W:i]); lo[i]=min(b[2] for b in m.bars[i-W:i])
    for i in range(W+3,n):
        if m.atr[i] is None: continue
        b=m.bars[i]
        for j in range(i-3,i):
            if hi[j] is None: continue
            if m.close[j]>hi[j] and hi[j]-lo[j]>2*m.atr[i] and m.close[i]<hi[j] and bear_bar(b):
                stop=max(x[1] for x in m.bars[j:i+1])+TICK
                out.append((i,-1,stop,None)); break
            if m.close[j]<lo[j] and hi[j]-lo[j]>2*m.atr[i] and m.close[i]>lo[j] and bull_bar(b):
                stop=min(x[2] for x in m.bars[j:i+1])-TICK
                out.append((i,1,stop,None)); break
    return out

def sig_double(m):
    out=[]; used=set()
    for i in range(80,len(m.bars)):
        if m.atr[i] is None: continue
        sw=swings_upto(m,i)
        highs=[s for s in sw if s[2]=='H']; lows=[s for s in sw if s[2]=='L']
        if len(highs)>=2:
            (ia,ha,_),(ib,hb,_)=highs[-2],highs[-1]
            if 10<=ib-ia<=80 and abs(ha-hb)<=0.35*m.atr[i] and ib not in used:
                neck=min(x[2] for x in m.bars[ia:ib+1])
                if m.close[i-1]>=neck and m.close[i]<neck and max(ha,hb)-neck>1.0*m.atr[i]:
                    out.append((i,-1,m.bars[i][1]+TICK,None)); used.add(ib)
        if len(lows)>=2:
            (ia,la,_),(ib,lb,_)=lows[-2],lows[-1]
            if 10<=ib-ia<=80 and abs(la-lb)<=0.35*m.atr[i] and ('L',ib) not in used:
                neck=max(x[1] for x in m.bars[ia:ib+1])
                if m.close[i-1]<=neck and m.close[i]>neck and neck-min(la,lb)>1.0*m.atr[i]:
                    out.append((i,1,m.bars[i][2]-TICK,None)); used.add(('L',ib))
    return out

def sig_range_fade(m):
    out=[]; W=60
    for i in range(W+10,len(m.bars)):
        if m.atr[i] is None or m.adx[i] is None or m.ema20[i] is None or m.ema20[i-10] is None: continue
        if m.adx[i]>=25: continue
        if abs(m.ema20[i]-m.ema20[i-10])>0.5*m.atr[i]: continue
        seg=m.bars[i-W:i]
        hi=max(b[1] for b in seg); lo=min(b[2] for b in seg); width=hi-lo
        if not (2.0*m.atr[i]<=width<=10*m.atr[i]): continue
        b=m.bars[i]; mid=(hi+lo)/2
        if m.close[i]>hi-0.20*width and bear_bar(b):
            stop=hi+TICK; risk=stop-b[3]
            if risk>0 and (b[3]-mid)>=0.8*risk: out.append((i,-1,stop,mid))
        elif m.close[i]<lo+0.20*width and bull_bar(b):
            stop=lo-TICK; risk=b[3]-stop
            if risk>0 and (mid-b[3])>=0.8*risk: out.append((i,1,stop,mid))
    return out

def sig_breakout_pullback(m):
    out=[]; n=len(m.bars)
    for j in range(30,n-8):
        if m.atr[j] is None: continue
        b=m.bars[j]; rng=b[1]-b[2]
        if rng<=0: continue
        prior_hi=max(x[1] for x in m.bars[j-20:j])
        prior_lo=min(x[2] for x in m.bars[j-20:j])
        # 向上突破
        if m.close[j]>prior_hi and rng>1.1*m.atr[j] and (b[3]-b[2])/rng>=0.75:
            pb_low=None
            for i in range(j+1,min(j+7,n)):
                if m.close[i]<prior_hi-0.2*m.atr[j]: break
                if m.bars[i][2]<=prior_hi+0.5*m.atr[j]:
                    pb_low=m.bars[i][2] if pb_low is None else min(pb_low,m.bars[i][2])
                if pb_low is not None and bull_bar(m.bars[i]) and m.close[i]>prior_hi:
                    out.append((i,1,pb_low-TICK,None)); break
        # 向下突破
        if m.close[j]<prior_lo and rng>1.1*m.atr[j] and (b[1]-b[3])/rng>=0.75:
            pb_high=None
            for i in range(j+1,min(j+7,n)):
                if m.close[i]>prior_lo+0.2*m.atr[j]: break
                if m.bars[i][1]>=prior_lo-0.5*m.atr[j]:
                    pb_high=m.bars[i][1] if pb_high is None else max(pb_high,m.bars[i][1])
                if pb_high is not None and bear_bar(m.bars[i]) and m.close[i]<prior_lo:
                    out.append((i,-1,pb_high+TICK,None)); break
    return sorted(set(out))

SETUPS={
 "brooks_h2l2":sig_h2l2,
 "brooks_wedge":sig_wedge,
 "brooks_failed_breakout":sig_failed_breakout,
 "brooks_double_top_bottom":sig_double,
 "brooks_range_fade":sig_range_fade,
 "brooks_breakout_pullback":sig_breakout_pullback,
}

def execute(m,signals,cloud_gate=False,r_mult=2.0,max_hold=72):
    trades=[]; busy_until=-1
    n=len(m.bars)
    for (i,d,stop,target) in signals:
        if i<=busy_until or i+1>=n: continue
        if cloud_gate and m.cloud_dir(i)!=d: continue
        if m.atr[i] is None: continue
        trigger=(m.bars[i][1]+TICK) if d==1 else (m.bars[i][2]-TICK)
        entry=None; entry_i=None
        for j in range(i+1,min(i+4,n)):
            o,h,l,c=m.bars[j]
            if d==1 and h>=trigger: entry=max(o,trigger); entry_i=j; break
            if d==-1 and l<=trigger: entry=min(o,trigger); entry_i=j; break
        if entry is None: continue
        risk=abs(entry-stop)
        if risk<0.15*m.atr[i] or risk>3.0*m.atr[i]: continue
        tgt=target if target is not None else entry+d*r_mult*risk
        if d*(tgt-entry)<=0: continue
        exit_px=None; exit_i=None
        for j in range(entry_i,min(entry_i+max_hold,n)):
            o,h,l,c=m.bars[j]
            stop_hit=(l<=stop) if d==1 else (h>=stop)
            tgt_hit=(h>=tgt) if d==1 else (l<=tgt)
            if stop_hit: exit_px=stop; exit_i=j; break
            if tgt_hit: exit_px=tgt; exit_i=j; break
        if exit_px is None:
            exit_i=min(entry_i+max_hold,n-1); exit_px=m.close[exit_i]
        pnl=d*(exit_px-entry)*PT-FEE-SPREAD*PT
        trades.append((entry_i,exit_i,d,round(pnl,2),round(d*(exit_px-entry)/risk,2)))
        busy_until=exit_i
    return trades

def stats(trades,nbars):
    if not trades: return {"trades":0,"pf":None,"net":0,"maxdd":0,"win":None,"is_pf":None,"oos_pf":None,"oos_trades":0}
    vals=[t[3] for t in trades]
    w=sum(v for v in vals if v>0); l=-sum(v for v in vals if v<0)
    cum=peak=maxdd=0
    for v in vals:
        cum+=v; peak=max(peak,cum); maxdd=min(maxdd,cum-peak)
    split=int(nbars*0.7)
    def pf(vs):
        ww=sum(v for v in vs if v>0); ll=-sum(v for v in vs if v<0)
        return round(ww/ll,2) if ll>0 else (9.99 if ww>0 else None)
    isv=[t[3] for t in trades if t[0]<split]; oos=[t[3] for t in trades if t[0]>=split]
    return {"trades":len(trades),"pf":round(w/l,2) if l>0 else None,"net":round(sum(vals),1),
            "maxdd":round(maxdd,1),"win":round(100*sum(1 for v in vals if v>0)/len(vals),1),
            "avg_r":round(sum(t[4] for t in trades)/len(trades),2),
            "is_pf":pf(isv),"oos_pf":pf(oos),"oos_trades":len(oos)}

def grade(main_h1,long_h1):
    """证据等级: 长数据OOS与主样本OOS双验"""
    def ok(s): return s["oos_pf"] is not None and s["oos_pf"]>1.2 and s["oos_trades"]>=20
    def mid(s): return s["oos_pf"] is not None and s["oos_pf"]>1.0 and s["oos_trades"]>=15
    if ok(main_h1) and ok(long_h1): return "A"
    if mid(main_h1) and mid(long_h1): return "B"
    return "C"

def main():
    datasets={}
    t,b=load_m5_resample(DATA_MAIN,60); datasets["main_H1"]=M(t,b)
    t,b=load_m5_resample(DATA_MAIN,15); datasets["main_M15"]=M(t,b)
    t,b=load_h1(DATA_LONG); datasets["long_H1"]=M(t,b)
    for k,m in datasets.items(): print(k,len(m.bars),m.times[0],m.times[-1],flush=True)
    results={}
    for name,fn in SETUPS.items():
        results[name]={}
        for ds,m in datasets.items():
            sigs=fn(m)
            max_hold=192 if ds=="main_M15" else 72
            for gate in (False,True):
                tr=execute(m,sigs,cloud_gate=gate,max_hold=max_hold)
                results[name][f"{ds}|cloud={'on' if gate else 'off'}"]=stats(tr,len(m.bars))
            print(name,ds,"signals",len(sigs),flush=True)
        # 邻域: 目标R 1.5/2.5 (main_H1, 无云门)
        m=datasets["main_H1"]; sigs=fn(m)
        for r in (1.5,2.5):
            tr=execute(m,sigs,cloud_gate=False,r_mult=r)
            results[name][f"main_H1|R={r}"]=stats(tr,len(m.bars))
    print(json.dumps(results,ensure_ascii=False,indent=1))
    with open("/tmp/brooks_results.json","w") as f: json.dump(results,f,ensure_ascii=False,indent=1)

if __name__=="__main__":
    main()
