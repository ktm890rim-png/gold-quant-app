#!/usr/bin/env python3
"""全网策略挖掘第一批: 思路级独立重写, H1 回测, 云门/分级止损搭配。"""
import csv, json, math
from datetime import datetime, timezone

def load(path, agg_h1=False):
    rows=[]
    with open(path) as f:
        for r in csv.DictReader(f):
            t=datetime.fromisoformat(r['time'])
            rows.append((t,float(r['open']),float(r['high']),float(r['low']),float(r['close'])))
    if agg_h1:
        out={}
        for t,o,h,l,c in rows:
            k=t.replace(minute=0,second=0)
            if k in out:
                oo,hh,ll,_=out[k]; out[k]=(oo,max(hh,h),min(ll,l),c)
            else: out[k]=(o,h,l,c)
        return [(k,)+v for k,v in sorted(out.items())]
    # drop flat tail bar duplicates
    return [r for r in rows if r[2]>r[3] or True][:-1] if rows and rows[-1][1]==rows[-1][4]==rows[-1][2] else rows

MAIN=load('/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261123.csv',True)
LONG=load('/home/hatch/workspace/mt5-trader/data/XAUUSD_H1.csv')

def ema(x,n):
    k=2/(n+1); out=[x[0]]
    for v in x[1:]: out.append(out[-1]+k*(v-out[-1]))
    return out
def sma(x,n):
    out=[None]*len(x); s=0
    for i,v in enumerate(x):
        s+=v
        if i>=n: s-=x[i-n]
        if i>=n-1: out[i]=s/n
    return out
def atr(H,L,C,n=14):
    out=[None]*len(C); tr=[H[0]-L[0]]
    for i in range(1,len(C)): tr.append(max(H[i]-L[i],abs(H[i]-C[i-1]),abs(L[i]-C[i-1])))
    a=sum(tr[:n])/n; out[n-1]=a
    for i in range(n,len(C)):
        a=(a*(n-1)+tr[i])/n; out[i]=a
    return out
def rsi(C,n=14):
    out=[None]*len(C); g=l=0
    for i in range(1,n+1):
        d=C[i]-C[i-1]; g+=max(d,0); l+=max(-d,0)
    g/=n; l/=n; out[n]=100-100/(1+g/max(l,1e-9))
    for i in range(n+1,len(C)):
        d=C[i]-C[i-1]; g=(g*(n-1)+max(d,0))/n; l=(l*(n-1)+max(-d,0))/n
        out[i]=100-100/(1+g/max(l,1e-9))
    return out
def wma(x,n):
    out=[None]*len(x); w=sum(range(1,n+1))
    for i in range(n-1,len(x)):
        out[i]=sum(x[i-n+1+j]*(j+1) for j in range(n))/w
    return out

class D:
    def __init__(s,bars):
        s.t=[b[0] for b in bars]; s.O=[b[1] for b in bars]; s.H=[b[2] for b in bars]
        s.L=[b[3] for b in bars]; s.C=[b[4] for b in bars]; s.n=len(bars)
        s.atr=atr(s.H,s.L,s.C)
        # Ichimoku cloud (displaced): senkou A/B at i from data i-26
        def mid(n):
            out=[None]*s.n
            for i in range(n-1,s.n): out[i]=(max(s.H[i-n+1:i+1])+min(s.L[i-n+1:i+1]))/2
            return out
        ten, kij, senB = mid(9), mid(26), mid(52)
        s.cloud_top=[None]*s.n; s.cloud_bot=[None]*s.n
        for i in range(s.n):
            j=i-26
            if j>=0 and ten[j] and kij[j] and senB[j]:
                a=(ten[j]+kij[j])/2; b=senB[j]
                s.cloud_top[i]=max(a,b); s.cloud_bot[i]=min(a,b)
        e20=ema(s.C,20)
        s.always=[0]*s.n
        for i in range(1,s.n):
            if s.C[i]>e20[i] and e20[i]>e20[i-1]: s.always[i]=1
            elif s.C[i]<e20[i] and e20[i]<e20[i-1]: s.always[i]=-1

def run(d, sig, stop_mult=2.0, staged=False):
    """sig[i]=desired dir at close i; exec next open. 0.02手 $2/pt, cost/trade 0.36+0.30*2 U."""
    trades=[]; pos=0; entry=0; stop=0; half_done=False; entry_i=0; remain=1.0
    def close(i,px,frac=None):
        nonlocal remain
        f=remain if frac is None else frac
        pnl=(px-entry)*pos*2*f-(0.36+0.6)*f
        trades.append((entry_i,i,pnl)); remain-=f
    for i in range(d.n-1):
        a=d.atr[i]
        if pos!=0 and a:
            # intrabar stop check on bar i (entered earlier)
            if pos>0 and d.L[i]<=stop: close(i,stop); pos=0
            elif pos<0 and d.H[i]>=stop: close(i,stop); pos=0
            elif staged and not half_done and a:
                adv=(entry-d.C[i])*pos
                if adv>=1.0*a:
                    close(i,d.C[i],0.5); half_done=True
        want=sig[i]
        if want!=pos:
            px=d.O[i+1]
            if pos!=0: close(i+1,px); pos=0
            if want!=0 and a:
                pos=want; entry=px; entry_i=i+1; half_done=False; remain=1.0
                stop=px-want*stop_mult*a
    if pos!=0: close(d.n-1,d.C[-1])
    return trades

def stats(trades, split_i=None):
    def agg(ts):
        if not ts: return dict(trades=0,pf=0,net=0,maxdd=0)
        gp=sum(p for _,_,p in ts if p>0); gl=-sum(p for _,_,p in ts if p<0)
        eq=peak=dd=0
        for _,_,p in sorted(ts,key=lambda x:x[1]):
            eq+=p; peak=max(peak,eq); dd=min(dd,eq-peak)
        return dict(trades=len(ts),pf=round(gp/gl,2) if gl else 99,net=round(sum(p for _,_,p in ts)),maxdd=round(dd))
    r=agg(trades)
    if split_i:
        r['is']=agg([t for t in trades if t[0]<split_i])
        r['oos']=agg([t for t in trades if t[0]>=split_i])
    return r

# ---------- 策略信号 (desired direction) ----------
def s_supertrend(d,mult=3.0,n=10):
    a=atr(d.H,d.L,d.C,n); sig=[0]*d.n; trend=0; up=lo=None
    for i in range(d.n):
        if not a[i]: continue
        hl=(d.H[i]+d.L[i])/2; bu,bl=hl+mult*a[i],hl-mult*a[i]
        up=bu if up is None or bu<up or d.C[i-1]>up else up
        lo=bl if lo is None or bl>lo or d.C[i-1]<lo else lo
        if d.C[i]>up: trend=1
        elif d.C[i]<lo: trend=-1
        sig[i]=trend
    return sig
def s_halftrend(d,mult=2.0):
    return s_supertrend(d,mult,14)
def s_utbot(d,mult=1.0):
    a=atr(d.H,d.L,d.C,10); sig=[0]*d.n; trail=None; trend=0
    for i in range(d.n):
        if not a[i]: continue
        loss=mult*a[i]
        if trail is None: trail=d.C[i]-loss
        elif d.C[i]>trail and d.C[i-1]>trail: trail=max(trail,d.C[i]-loss)
        elif d.C[i]<trail and d.C[i-1]<trail: trail=min(trail,d.C[i]+loss)
        elif d.C[i]>trail: trail=d.C[i]-loss
        else: trail=d.C[i]+loss
        if d.C[i-1]<=trail and d.C[i]>trail: trend=1
        elif d.C[i-1]>=trail and d.C[i]<trail: trend=-1
        sig[i]=trend
    return sig
def s_chandelier(d):
    a=d.atr; sig=[0]*d.n; trend=0
    for i in range(22,d.n):
        if not a[i]: continue
        hh=max(d.H[i-21:i+1]); ll=min(d.L[i-21:i+1])
        if d.C[i]>hh-3*a[i] and trend<=0 and d.C[i]>max(d.H[i-21:i]): trend=1
        elif d.C[i]<ll+3*a[i] and trend>=0 and d.C[i]<min(d.L[i-21:i]): trend=-1
        sig[i]=trend
    return sig
def s_psar(d):
    sig=[0]*d.n; trend=1; af=0.02; ep=d.H[0]; sar=d.L[0]
    for i in range(1,d.n):
        sar=sar+af*(ep-sar)
        if trend>0:
            sar=min(sar,d.L[i-1],d.L[i-2] if i>1 else d.L[i-1])
            if d.L[i]<sar: trend=-1; sar=ep; ep=d.L[i]; af=0.02
            elif d.H[i]>ep: ep=d.H[i]; af=min(af+0.02,0.2)
        else:
            sar=max(sar,d.H[i-1],d.H[i-2] if i>1 else d.H[i-1])
            if d.H[i]>sar: trend=1; sar=ep; ep=d.H[i]; af=0.02
            elif d.L[i]<ep: ep=d.L[i]; af=min(af+0.02,0.2)
        sig[i]=trend
    return sig
def s_hull(d,n=20):
    half=int(n/2); sq=int(math.sqrt(n))
    w1=wma(d.C,half); w2=wma(d.C,n)
    raw=[(2*w1[i]-w2[i]) if w1[i] and w2[i] else None for i in range(d.n)]
    # wma of raw ignoring None head
    sig=[0]*d.n; vals=[(i,v) for i,v in enumerate(raw) if v is not None]
    xs=[v for _,v in vals]; h=wma(xs,sq)
    for k,(i,_) in enumerate(vals):
        if h[k] is not None: sig[i]=1 if d.C[i]>h[k] else -1
    return sig
def s_keltner(d):
    e=ema(d.C,20); a=d.atr; sig=[0]*d.n; trend=0
    for i in range(d.n):
        if not a[i]: continue
        if d.C[i]>e[i]+1.5*a[i]: trend=1
        elif d.C[i]<e[i]-1.5*a[i]: trend=-1
        sig[i]=trend
    return sig
def s_donchian(d,n=20):
    sig=[0]*d.n; trend=0
    for i in range(n,d.n):
        if d.C[i]>max(d.H[i-n:i]): trend=1
        elif d.C[i]<min(d.L[i-n:i]): trend=-1
        sig[i]=trend
    return sig
def s_bollinger(d):
    m=sma(d.C,20); sig=[0]*d.n; trend=0
    for i in range(20,d.n):
        sd=math.sqrt(sum((x-m[i])**2 for x in d.C[i-19:i+1])/20)
        if d.C[i]>m[i]+2*sd: trend=1
        elif d.C[i]<m[i]-2*sd: trend=-1
        sig[i]=trend
    return sig
def s_squeeze(d):
    m=sma(d.C,20); e=ema(d.C,20); a=d.atr; sig=[0]*d.n
    for i in range(20,d.n):
        sd=math.sqrt(sum((x-m[i])**2 for x in d.C[i-19:i+1])/20)
        sq_on=(m[i]+2*sd)<(e[i]+1.5*a[i]) and (m[i]-2*sd)>(e[i]-1.5*a[i])
        mom=d.C[i]-d.C[i-10]
        sig[i]=0 if sq_on else (1 if mom>0 else -1)
    return sig
def s_vwap(d):
    sig=[0]*d.n; day=None; pv=v=0
    for i in range(d.n):
        if d.t[i].date()!=day: day=d.t[i].date(); pv=v=0
        tp=(d.H[i]+d.L[i]+d.C[i])/3; vol=max(d.H[i]-d.L[i],0.01)
        pv+=tp*vol; v+=vol; vw=pv/v
        sig[i]=1 if d.C[i]>vw else -1
    return sig
def s_adx_dmi(d,n=14):
    sig=[0]*d.n; pdm=mdm=tr_s=0; pdi=mdi=0
    for i in range(1,d.n):
        up=d.H[i]-d.H[i-1]; dn=d.L[i-1]-d.L[i]
        pdm_i=up if up>dn and up>0 else 0; mdm_i=dn if dn>up and dn>0 else 0
        tr=max(d.H[i]-d.L[i],abs(d.H[i]-d.C[i-1]),abs(d.L[i]-d.C[i-1]))
        if i<=n: pdm+=pdm_i; mdm+=mdm_i; tr_s+=tr
        else:
            pdm=pdm-pdm/n+pdm_i; mdm=mdm-mdm/n+mdm_i; tr_s=tr_s-tr_s/n+tr
        if tr_s>0 and i>=n:
            pdi=100*pdm/tr_s; mdi=100*mdm/tr_s
            sig[i]=1 if pdi>mdi else -1
    return sig
def s_stochrsi(d):
    r=rsi(d.C); sig=[0]*d.n; trend=0
    for i in range(28,d.n):
        w=[x for x in r[i-13:i+1] if x is not None]
        if len(w)<14 or max(w)==min(w): continue
        sr=(r[i]-min(w))/(max(w)-min(w))*100
        if sr>80: trend=1
        elif sr<20: trend=-1
        sig[i]=trend
    return sig
def s_cci(d,n=20):
    tp=[(d.H[i]+d.L[i]+d.C[i])/3 for i in range(d.n)]; m=sma(tp,n)
    sig=[0]*d.n; trend=0
    for i in range(n,d.n):
        md=sum(abs(x-m[i]) for x in tp[i-n+1:i+1])/n
        cci=(tp[i]-m[i])/(0.015*md) if md else 0
        if cci>100: trend=1
        elif cci<-100: trend=-1
        sig[i]=trend
    return sig
def s_williams(d,n=14):
    sig=[0]*d.n; trend=0
    for i in range(n,d.n):
        hh=max(d.H[i-n+1:i+1]); ll=min(d.L[i-n+1:i+1])
        wr=-100*(hh-d.C[i])/(hh-ll) if hh>ll else -50
        if wr>-20: trend=1
        elif wr<-80: trend=-1
        sig[i]=trend
    return sig
def s_pivot(d):
    sig=[0]*d.n; day=None; piv=r1=s1=None; ph=pl=pc=None
    for i in range(d.n):
        if d.t[i].date()!=day:
            if ph is not None:
                piv=(ph+pl+pc)/3; r1=2*piv-pl; s1=2*piv-ph
            day=d.t[i].date(); ph,pl=d.H[i],d.L[i]
        ph=max(ph,d.H[i]); pl=min(pl,d.L[i]); pc=d.C[i]
        if piv: sig[i]=1 if d.C[i]>r1 else (-1 if d.C[i]<s1 else 0)
    return sig
def s_fib_pullback(d):
    e=ema(d.C,50); sig=[0]*d.n; trend=0
    for i in range(50,d.n):
        hh=max(d.H[i-49:i+1]); ll=min(d.L[i-49:i+1]); rng=hh-ll
        if d.C[i]>e[i] and d.C[i]<=hh-0.382*rng and d.C[i]>=hh-0.618*rng: trend=1
        elif d.C[i]<e[i] and d.C[i]>=ll+0.382*rng and d.C[i]<=ll+0.618*rng: trend=-1
        sig[i]=trend
    return sig
def s_nr7(d):
    sig=[0]*d.n; trend=0
    for i in range(7,d.n):
        rng=[d.H[j]-d.L[j] for j in range(i-6,i+1)]
        if rng[-1]==min(rng):
            if d.C[i]>d.H[i-1]: trend=1
            elif d.C[i]<d.L[i-1]: trend=-1
        sig[i]=trend
    return sig
def s_inside(d):
    sig=[0]*d.n; trend=0
    for i in range(2,d.n):
        if d.H[i-1]<=d.H[i-2] and d.L[i-1]>=d.L[i-2]:
            if d.C[i]>d.H[i-2]: trend=1
            elif d.C[i]<d.L[i-2]: trend=-1
        sig[i]=trend
    return sig
def s_orb_london(d):
    sig=[0]*d.n; day=None; hi=lo=None; trend=0
    for i in range(d.n):
        if d.t[i].date()!=day: day=d.t[i].date(); hi=lo=None; trend=0
        h=d.t[i].hour
        if h==8: hi,lo=d.H[i],d.L[i]  # 伦敦开盘首小时(UTC)
        elif hi is not None and h>8:
            if d.C[i]>hi: trend=1
            elif d.C[i]<lo: trend=-1
        sig[i]=trend
    return sig
def s_dualma(d):
    f=ema(d.C,10); s=ema(d.C,50)
    return [1 if f[i]>s[i] else -1 for i in range(d.n)]
def s_macd(d):
    f=ema(d.C,12); s=ema(d.C,26); mac=[f[i]-s[i] for i in range(d.n)]
    sigl=ema(mac,9)
    return [1 if mac[i]>sigl[i] else -1 for i in range(d.n)]
def s_rsi_mom(d):
    r=rsi(d.C); sig=[0]*d.n; trend=0
    for i in range(d.n):
        if r[i] is None: continue
        if r[i]>55: trend=1
        elif r[i]<45: trend=-1
        sig[i]=trend
    return sig
def s_tk_cross(d):
    def mid(n):
        out=[None]*d.n
        for i in range(n-1,d.n): out[i]=(max(d.H[i-n+1:i+1])+min(d.L[i-n+1:i+1]))/2
        return out
    ten,kij=mid(9),mid(26); sig=[0]*d.n; trend=0
    for i in range(d.n):
        if ten[i] and kij[i]:
            if ten[i]>kij[i]: trend=1
            elif ten[i]<kij[i]: trend=-1
        sig[i]=trend
    return sig
def s_fvg(d):
    sig=[0]*d.n; trend=0
    for i in range(2,d.n):
        if d.L[i]>d.H[i-2]: trend=1   # 看涨FVG
        elif d.H[i]<d.L[i-2]: trend=-1
        sig[i]=trend
    return sig

STRATS=[
 ('supertrend','trend','Supertrend(10,3) ATR通道翻转',s_supertrend),
 ('halftrend','trend','HalfTrend式 ATR14x2 通道',s_halftrend),
 ('utbot','trend','UT Bot ATR跟踪线翻转',s_utbot),
 ('chandelier','trend','Chandelier Exit 22根3ATR突破',s_chandelier),
 ('psar','trend','Parabolic SAR',s_psar),
 ('hull','trend','Hull MA20 价格在其上做多',s_hull),
 ('keltner','breakout','Keltner通道1.5ATR突破',s_keltner),
 ('donchian20','breakout','Donchian20/海龟突破',s_donchian),
 ('bollinger','breakout','布林带2σ突破',s_bollinger),
 ('squeeze','volatility','Squeeze Momentum 挤压释放动量',s_squeeze),
 ('vwap','session','日内VWAP上下方向',s_vwap),
 ('adx_dmi','trend','ADX/DMI +DI/-DI方向',s_adx_dmi),
 ('stochrsi','momentum','Stochastic RSI 80/20动量',s_stochrsi),
 ('cci','momentum','CCI±100动量',s_cci),
 ('williams','momentum','Williams %R -20/-80动量',s_williams),
 ('pivot','session','日枢轴R1/S1突破',s_pivot),
 ('fib_pullback','trend','斐波那契38.2-61.8回撤顺势',s_fib_pullback),
 ('nr7','volatility','NR7窄幅突破',s_nr7),
 ('inside_bar','volatility','Inside Bar母线突破',s_inside),
 ('orb_london','session','伦敦开盘区间突破ORB',s_orb_london),
 ('dualma','trend','双均线EMA10/50',s_dualma),
 ('macd','trend','MACD信号线方向',s_macd),
 ('rsi_mom','momentum','RSI55/45动量',s_rsi_mom),
 ('tk_cross','ichimoku','Ichimoku TK交叉',s_tk_cross),
 ('fvg','smc','FVG缺口方向',s_fvg),
]

def cloud_gate(d,sig,hyst=0.0):
    out=[]
    for i,s in enumerate(sig):
        if s>0 and d.cloud_top[i] and d.C[i]>d.cloud_top[i]+hyst*(d.atr[i] or 0): out.append(1)
        elif s<0 and d.cloud_bot[i] and d.C[i]<d.cloud_bot[i]-hyst*(d.atr[i] or 0): out.append(-1)
        else: out.append(0)
    return out
def always_gate(d,sig):
    return [s if s!=0 and d.always[i]==s else 0 for i,s in enumerate(sig)]

results=[]
dm,dl=D(MAIN),D(LONG)
for sid,fam,desc,fn in STRATS:
    variants={}
    for name,transform,staged in [
        ('base',lambda d,s:s,False),
        ('cloud',lambda d,s:cloud_gate(d,s),False),
        ('cloud+always',lambda d,s:always_gate(d,cloud_gate(d,s)),False),
        ('cloud+hyst0.5',lambda d,s:cloud_gate(d,s,0.5),False),
        ('cloud+staged',lambda d,s:cloud_gate(d,s),True),
    ]:
        sm=transform(dm,fn(dm)); sl=transform(dl,fn(dl))
        variants[name]={
          'main':stats(run(dm,sm,staged=staged),int(dm.n*0.7)),
          'long':stats(run(dl,sl,staged=staged),int(dl.n*0.7)),
        }
    # 证据门: 长数据 IS PF>=1.0 且全样本 PF>=1.1, 取过门中长PF最高变体
    passed=[(v['long']['pf'],k) for k,v in variants.items()
            if v['long'].get('is',{}).get('pf',0)>=1.0 and v['long']['pf']>=1.1 and v['long']['trades']>=30]
    best=max(passed)[1] if passed else None
    results.append(dict(id=sid,family=fam,desc=desc,variants=variants,best=best))
    b=variants[best] if best else variants['base']
    print(f"{sid:14s} best={best or 'NONE':14s} mainPF={b['main']['pf']} longPF={b['long']['pf']} longIS={b['long']['is']['pf']} tradesL={b['long']['trades']}")

json.dump(results,open('/tmp/mining_raw.json','w'),ensure_ascii=False,indent=1)
print('main bars',dm.n,'long bars',dl.n)
