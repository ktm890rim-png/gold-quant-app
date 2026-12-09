#!/usr/bin/env python3
"""Mass micro-strategy generation: >=10k combos, C-core backtest.
口径: 信号收线确认、次根开盘成交、硬止损2ATR(入场ATR)、手续费0.36U/笔+点差0.30
(0.02手每点2U => 每笔成本价差 0.30+0.18=0.48)。IS/OOS=前70%/后30%(按入场bar)。
证据门: 长数据 IS PF>=1.0 且 全样本 PF>=1.1 (M15无长数据, 证据封顶观察)。
"""
import numpy as np, pandas as pd, json, os, subprocess, itertools, time
from datetime import datetime, timezone

HR = os.path.expanduser("~/workspace/gold-quant-app/hunter-reports")
DATA = os.path.expanduser("~/workspace/mt5-trader/data")
t0 = time.time()

# ---------- data ----------
def load(path):
    df = pd.read_csv(path, parse_dates=["time"])
    df = df.drop_duplicates("time").sort_values("time").reset_index(drop=True)
    # drop degenerate tail bars (o=h=l=c repeated) keep as is except last flat stub
    return df

def resample(df, rule):
    d = df.set_index("time").resample(rule).agg(
        open=("open","first"),high=("high","max"),low=("low","min"),close=("close","last"))
    return d.dropna().reset_index()

main_m5 = load(f"{DATA}/XAUUSD_M5_fresh_20261123.csv")
long_h1 = load(f"{DATA}/XAUUSD_H1.csv")
# trim long flat tail (repeated identical bars at end)
while len(long_h1)>2 and long_h1.iloc[-1][["open","high","low","close"]].nunique()==1 \
      and long_h1.iloc[-1]["close"]==long_h1.iloc[-2]["close"]:
    long_h1 = long_h1.iloc[:-1]

DATASETS = {  # name -> (df, tf)
 "main_M15": (resample(main_m5,"15min"),"M15"),
 "main_H1":  (resample(main_m5,"1h"),"H1"),
 "main_H4":  (resample(main_m5,"4h"),"H4"),
 "long_H1":  (long_h1[["time","open","high","low","close"]].copy(),"H1"),
 "long_H4":  (resample(long_h1,"4h"),"H4"),
}
for k,(df,tf) in DATASETS.items():
    print(k, len(df), df.time.iloc[0], "->", df.time.iloc[-1], flush=True)

# ---------- indicators ----------
def sma(x,p): return pd.Series(x).rolling(p).mean().values
def ema(x,p): return pd.Series(x).ewm(span=p,adjust=False).mean().values
def atr(h,l,c,p=14):
    pc=np.roll(c,1); pc[0]=c[0]
    tr=np.maximum(h-l,np.maximum(np.abs(h-pc),np.abs(l-pc)))
    return pd.Series(tr).ewm(alpha=1/p,adjust=False).mean().values
def rsi(c,p=14):
    d=np.diff(c,prepend=c[0]); up=np.where(d>0,d,0); dn=np.where(d<0,-d,0)
    ru=pd.Series(up).ewm(alpha=1/p,adjust=False).mean().values
    rd=pd.Series(dn).ewm(alpha=1/p,adjust=False).mean().values
    return 100-100/(1+ru/np.maximum(rd,1e-12))
def ffill_state(sig):
    """sig with 0=keep previous state; returns filled int8"""
    out=np.zeros(len(sig),dtype=np.int8); cur=0
    for i,v in enumerate(sig):
        if v!=0: cur=v
        out[i]=cur
    return out
def sign_dir(a,b):
    return np.where(a>b,1,np.where(a<b,-1,0)).astype(np.int8)

class DS:
    def __init__(self,df):
        self.t=df.time.values; self.o=df.open.values.astype(float)
        self.h=df.high.values.astype(float); self.l=df.low.values.astype(float)
        self.c=df.close.values.astype(float); self.n=len(df)
        self.hour=pd.to_datetime(df.time).dt.hour.values
        self.date=pd.to_datetime(df.time).dt.date.values
        self.atr=atr(self.h,self.l,self.c,14)
        # ichimoku cloud (displaced 26: cloud at bar i uses values from i-26)
        def mid(p):
            hh=pd.Series(self.h).rolling(p).max().values
            ll=pd.Series(self.l).rolling(p).min().values
            return (hh+ll)/2
        self.tenkan=mid(9); self.kijun=mid(26)
        span_a=(self.tenkan+self.kijun)/2; span_b=mid(52)
        self.cloud_top=np.full(self.n,np.nan); self.cloud_bot=np.full(self.n,np.nan)
        self.cloud_top[26:]=np.maximum(span_a,span_b)[:-26]
        self.cloud_bot[26:]=np.minimum(span_a,span_b)[:-26]
        # ADX
        up=np.diff(self.h,prepend=self.h[0]); dn=-np.diff(self.l,prepend=self.l[0])
        pdm=np.where((up>dn)&(up>0),up,0); mdm=np.where((dn>up)&(dn>0),dn,0)
        a=self.atr
        self.pdi=100*pd.Series(pdm).ewm(alpha=1/14,adjust=False).mean().values/np.maximum(a,1e-9)
        self.mdi=100*pd.Series(mdm).ewm(alpha=1/14,adjust=False).mean().values/np.maximum(a,1e-9)
        dx=100*np.abs(self.pdi-self.mdi)/np.maximum(self.pdi+self.mdi,1e-9)
        self.adx=pd.Series(dx).ewm(alpha=1/14,adjust=False).mean().values
        # always-in proxy: EMA20 distance+sign of slope (audit双特征实现)
        e20=ema(self.c,20); self.ai=np.where((self.c>e20)&(np.diff(e20,prepend=e20[0])>0),1,
                                       np.where((self.c<e20)&(np.diff(e20,prepend=e20[0])<0),-1,0)).astype(np.int8)
    def cloud_dir(self,hyst=0.0):
        m=hyst*self.atr
        return np.where(self.c>self.cloud_top+m,1,np.where(self.c<self.cloud_bot-m,-1,0)).astype(np.int8)

# ---------- signal families: name -> fn(ds)->int8 direction ----------
FAM={}
def fam(name):
    def deco(fn): FAM[name]=fn; return fn
    return deco

for p in [10,20,30,50,80,100]:
    FAM[f"ma_trend{p}"]=lambda d,p=p: sign_dir(d.c,sma(d.c,p))
for f,s in [(5,20),(10,30),(20,50),(20,100),(50,200)]:
    FAM[f"ma_cross{f}_{s}"]=lambda d,f=f,s=s: sign_dir(sma(d.c,f),sma(d.c,s))
for f,s in [(9,21),(12,26),(20,50)]:
    FAM[f"ema_cross{f}_{s}"]=lambda d,f=f,s=s: sign_dir(ema(d.c,f),ema(d.c,s))
for lb in [12,24,48,72,120,168]:
    FAM[f"tsmom{lb}"]=lambda d,lb=lb: sign_dir(d.c,np.roll(d.c,lb))*(np.arange(d.n)>=lb)
for p in [10,20,40,55]:
    def don(d,p=p):
        hh=pd.Series(d.h).rolling(p).max().shift(1).values
        ll=pd.Series(d.l).rolling(p).min().shift(1).values
        return ffill_state(np.where(d.c>hh,1,np.where(d.c<ll,-1,0)).astype(np.int8))
    FAM[f"donchian{p}"]=don
for a,b,cc in [(9,26,52),(7,22,44),(12,26,52)]:
    def ichi(d,a=a,b=b,cc=cc):
        def mid(p):
            return (pd.Series(d.h).rolling(p).max().values+pd.Series(d.l).rolling(p).min().values)/2
        sa=(mid(a)+mid(b))/2; sb=mid(cc)
        top=np.full(d.n,np.nan); bot=np.full(d.n,np.nan)
        top[b:]=np.maximum(sa,sb)[:-b]; bot[b:]=np.minimum(sa,sb)[:-b]
        return np.where(d.c>top,1,np.where(d.c<bot,-1,0)).astype(np.int8)
    FAM[f"ichimoku{a}_{b}_{cc}"]=ichi
    FAM[f"tk_cross{a}_{b}"]=lambda d,a=a,b=b: sign_dir(
        (pd.Series(d.h).rolling(a).max().values+pd.Series(d.l).rolling(a).min().values)/2,
        (pd.Series(d.h).rolling(b).max().values+pd.Series(d.l).rolling(b).min().values)/2)
def supertrend(d,p,mult):
    a=atr(d.h,d.l,d.c,p); hl2=(d.h+d.l)/2
    ub=hl2+mult*a; lb=hl2-mult*a
    out=np.zeros(d.n,dtype=np.int8); cur=1; fub=ub[0]; flb=lb[0]
    for i in range(1,d.n):
        fub=ub[i] if (ub[i]<fub or d.c[i-1]>fub) else fub
        flb=lb[i] if (lb[i]>flb or d.c[i-1]<flb) else flb
        if d.c[i]>fub: cur=1
        elif d.c[i]<flb: cur=-1
        out[i]=cur
    return out
for p,m in [(10,2),(10,3),(14,3)]:
    FAM[f"supertrend{p}_{m}"]=lambda d,p=p,m=m: supertrend(d,p,m)
for f,s,g in [(12,26,9),(8,17,9),(5,35,5)]:
    def macd(d,f=f,s=s,g=g):
        line=ema(d.c,f)-ema(d.c,s); hist=line-ema(line,g)
        return np.sign(hist).astype(np.int8)
    FAM[f"macd{f}_{s}_{g}"]=macd
for thr in [15,20,25]:
    FAM[f"adx_dmi{thr}"]=lambda d,thr=thr: np.where(d.adx>thr,sign_dir(d.pdi,d.mdi),0).astype(np.int8)
for p in [24,48]:
    tp=(d_tp:=None)
    FAM[f"vwap_proxy{p}"]=lambda d,p=p: sign_dir(d.c,sma((d.h+d.l+d.c)/3,p))
for p,m in [(20,1.5),(20,2),(10,1.5)]:
    def kelt(d,p=p,m=m):
        mid=ema(d.c,p); a=atr(d.h,d.l,d.c,p)
        return ffill_state(np.where(d.c>mid+m*a,1,np.where(d.c<mid-m*a,-1,0)).astype(np.int8))
    FAM[f"keltner{p}_{m}"]=kelt
for p,m in [(20,2),(20,1.5)]:
    def boll(d,p=p,m=m):
        mid=sma(d.c,p); sd=pd.Series(d.c).rolling(p).std().values
        return ffill_state(np.where(d.c>mid+m*sd,1,np.where(d.c<mid-m*sd,-1,0)).astype(np.int8))
    FAM[f"bollinger{p}_{m}"]=boll
for p in [7,14,21]:
    FAM[f"rsi_mom{p}"]=lambda d,p=p: np.where(rsi(d.c,p)>50,1,-1).astype(np.int8)
FAM["rsi_rev14"]=lambda d: ffill_state(np.where(rsi(d.c,14)<30,1,np.where(rsi(d.c,14)>70,-1,0)).astype(np.int8))
def stoch(d,p=14):
    ll=pd.Series(d.l).rolling(p).min().values; hh=pd.Series(d.h).rolling(p).max().values
    k=100*(d.c-ll)/np.maximum(hh-ll,1e-9); dd=sma(np.nan_to_num(k),3)
    return sign_dir(np.nan_to_num(k),dd)
FAM["stoch14"]=stoch
for p in [14,20]:
    def cci(d,p=p):
        tp=(d.h+d.l+d.c)/3; m=sma(tp,p)
        md=pd.Series(tp).rolling(p).apply(lambda x:np.mean(np.abs(x-x.mean())),raw=True).values
        return np.sign((tp-m)/np.maximum(0.015*md,1e-9)).astype(np.int8)
    FAM[f"cci{p}"]=cci
def psar(d):
    out=np.zeros(d.n,dtype=np.int8); cur=1; ep=d.h[0]; sar=d.l[0]; af=0.02
    for i in range(1,d.n):
        sar=sar+af*(ep-sar)
        if cur==1:
            sar=min(sar,d.l[i-1],d.l[max(i-2,0)])
            if d.l[i]<sar: cur=-1; sar=ep; ep=d.l[i]; af=0.02
            elif d.h[i]>ep: ep=d.h[i]; af=min(af+0.02,0.2)
        else:
            sar=max(sar,d.h[i-1],d.h[max(i-2,0)])
            if d.h[i]>sar: cur=1; sar=ep; ep=d.h[i]; af=0.02
            elif d.l[i]<ep: ep=d.l[i]; af=min(af+0.02,0.2)
        out[i]=cur
    return out
FAM["psar"]=psar
def atr_trail_dir(d,p,mult):  # UT Bot / chandelier proxy
    a=atr(d.h,d.l,d.c,p); out=np.zeros(d.n,dtype=np.int8); cur=0; stop=0.0
    for i in range(d.n):
        if cur==1:
            stop=max(stop,d.c[i]-mult*a[i])
            if d.c[i]<stop: cur=-1; stop=d.c[i]+mult*a[i]
        elif cur==-1:
            stop=min(stop,d.c[i]+mult*a[i])
            if d.c[i]>stop: cur=1; stop=d.c[i]-mult*a[i]
        else:
            cur=1; stop=d.c[i]-mult*a[i]
        out[i]=cur
    return out
for p,m in [(10,1),(10,2),(22,3)]:
    FAM[f"atr_trail{p}_{m}"]=lambda d,p=p,m=m: atr_trail_dir(d,p,m)
for lb in [5,10,20]:
    def hhhl(d,lb=lb):
        hh=pd.Series(d.h).rolling(lb).max().values; ll=pd.Series(d.l).rolling(lb).min().values
        return sign_dir(np.diff(np.nan_to_num(hh),prepend=np.nan_to_num(hh)[0]),np.diff(np.nan_to_num(ll),prepend=np.nan_to_num(ll)[0])*-1) \
            if False else np.where(np.diff(np.nan_to_num(hh),prepend=np.nan_to_num(hh)[0])>0,1,
                                   np.where(np.diff(np.nan_to_num(ll),prepend=np.nan_to_num(ll)[0])<0,-1,0)).astype(np.int8)
    FAM[f"hhhl{lb}"]=hhhl
def engulf(d):
    pc=np.roll(d.c,1); po=np.roll(d.o,1)
    bull=(d.c>d.o)&(pc<po)&(d.c>po)&(d.o<pc)
    bear=(d.c<d.o)&(pc>po)&(d.c<po)&(d.o>pc)
    return ffill_state(np.where(bull,1,np.where(bear,-1,0)).astype(np.int8))
FAM["engulfing"]=engulf
def pinbar(d):
    rng=np.maximum(d.h-d.l,1e-9); body=np.abs(d.c-d.o)
    up=(d.h-np.maximum(d.c,d.o))/rng; dn=(np.minimum(d.c,d.o)-d.l)/rng
    return ffill_state(np.where((dn>0.6)&(body/rng<0.3),1,
                                np.where((up>0.6)&(body/rng<0.3),-1,0)).astype(np.int8))
FAM["pinbar"]=pinbar
def session_mom(d,h0,h1):
    out=np.zeros(d.n,dtype=np.int8); open_px=None; cur_date=None
    for i in range(d.n):
        if d.date[i]!=cur_date: cur_date=d.date[i]; open_px=None
        if h0<=d.hour[i]<h1:
            if open_px is None: open_px=d.o[i]
            out[i]=1 if d.c[i]>open_px else (-1 if d.c[i]<open_px else 0)
    return out
FAM["london_mom"]=lambda d: session_mom(d,8,16)
FAM["ny_mom"]=lambda d: session_mom(d,13,21)
def orb(d):
    out=np.zeros(d.n,dtype=np.int8); cur_date=None; hi=lo=None; state=0
    for i in range(d.n):
        if d.date[i]!=cur_date: cur_date=d.date[i]; hi=lo=None; state=0
        if d.hour[i]==8:
            hi=d.h[i] if hi is None else max(hi,d.h[i])
            lo=d.l[i] if lo is None else min(lo,d.l[i])
        elif hi is not None and d.hour[i]>8:
            if d.c[i]>hi: state=1
            elif d.c[i]<lo: state=-1
            out[i]=state
    return out
FAM["london_orb"]=orb
def nr7(d):
    rng=d.h-d.l; mn=pd.Series(rng).rolling(7).min().values
    sig=np.zeros(d.n,dtype=np.int8)
    for i in range(7,d.n):
        if rng[i-1]<=mn[i-1]:
            if d.c[i]>d.h[i-1]: sig[i]=1
            elif d.c[i]<d.l[i-1]: sig[i]=-1
    return ffill_state(sig)
FAM["nr7_break"]=nr7
def inside(d):
    sig=np.zeros(d.n,dtype=np.int8)
    for i in range(2,d.n):
        if d.h[i-1]<d.h[i-2] and d.l[i-1]>d.l[i-2]:
            if d.c[i]>d.h[i-1]: sig[i]=1
            elif d.c[i]<d.l[i-1]: sig[i]=-1
    return ffill_state(sig)
FAM["inside_break"]=inside
for lb in [5,10]:
    def fvg(d,lb=lb):
        bull=np.zeros(d.n,bool); bear=np.zeros(d.n,bool)
        bull[2:]=d.l[2:]>d.h[:-2]; bear[2:]=d.h[2:]<d.l[:-2]
        rb=pd.Series(bull.astype(float)).rolling(lb).max().values>0
        rs=pd.Series(bear.astype(float)).rolling(lb).max().values>0
        return np.where(rb&~rs,1,np.where(rs&~rb,-1,0)).astype(np.int8)
    FAM[f"fvg_dir{lb}"]=fvg
def pivot_dir(d):
    out=np.zeros(d.n,dtype=np.int8); piv=None; cur=None; ph=pl=pc=None
    for i in range(d.n):
        if d.date[i]!=cur:
            if cur is not None: piv=(ph+pl+pc)/3
            cur=d.date[i]; ph,pl=d.h[i],d.l[i]
        ph=max(ph,d.h[i]); pl=min(pl,d.l[i]); pc=d.c[i]
        if piv is not None: out[i]=1 if d.c[i]>piv else -1
    return out
FAM["daily_pivot"]=pivot_dir
def squeeze(d):
    mid=sma(d.c,20); sd=pd.Series(d.c).rolling(20).std().values
    a=atr(d.h,d.l,d.c,20)
    mom=d.c-(sma(d.h,20)+sma(d.l,20))/2
    return np.sign(pd.Series(mom).rolling(5).mean().values).astype(np.int8)
FAM["squeeze_mom"]=squeeze
for p in [16,32]:
    def hull(d,p=p):
        wma=lambda x,n: pd.Series(x).rolling(n).apply(
            lambda v: np.dot(v,np.arange(1,n+1))/ (n*(n+1)/2),raw=True).values
        h=wma(2*wma(d.c,p//2)-wma(d.c,p),int(np.sqrt(p)))
        return sign_dir(d.c,h)
    FAM[f"hull{p}"]=hull
def heikin(d):
    hac=(d.o+d.h+d.l+d.c)/4; hao=np.zeros(d.n); hao[0]=d.o[0]
    for i in range(1,d.n): hao[i]=(hao[i-1]+hac[i-1])/2
    return np.where(hac>hao,1,-1).astype(np.int8)
FAM["heikin_ashi"]=heikin
for lb in [10,20]:
    FAM[f"roc{lb}"]=lambda d,lb=lb: sign_dir(d.c,np.roll(d.c,lb))*(np.arange(d.n)>=lb)
def elder(d):
    e=ema(d.c,13); line=ema(d.c,12)-ema(d.c,26); hist=line-ema(line,9)
    up=(np.diff(e,prepend=e[0])>0)&(np.diff(hist,prepend=hist[0])>0); dn=(np.diff(e,prepend=e[0])<0)&(np.diff(hist,prepend=hist[0])<0)
    return np.where(up,1,np.where(dn,-1,0)).astype(np.int8)
FAM["elder_impulse"]=elder
for p in [14,25]:
    def aroon(d,p=p):
        up=np.zeros(d.n); dn=np.zeros(d.n)
        for i in range(p,d.n):
            up[i]=100*(p-np.argmax(d.h[i-p:i+1][::-1]))/p
            dn[i]=100*(p-np.argmin(d.l[i-p:i+1][::-1]))/p
        return sign_dir(up,dn)
    FAM[f"aroon{p}"]=aroon
def vortex(d,p=14):
    vmp=np.abs(d.h-np.roll(d.l,1)); vmm=np.abs(d.l-np.roll(d.h,1))
    return sign_dir(pd.Series(vmp).rolling(p).sum().values,pd.Series(vmm).rolling(p).sum().values)
FAM["vortex14"]=vortex

print("families:",len(FAM),flush=True)

FILTERS=["none","cloud","cloud_hyst","always_in","adx20"]
EXITS=["fixed2atr","trail2atr","breakeven","tiered","target2r"]
DIRS=["both","long","short"]
SESSION_FAMS={"london_mom","ny_mom","london_orb","daily_pivot"}

# combo space
combos=[]
for fname in FAM:
    tfs=["M15","H1"] if fname in SESSION_FAMS else ["M15","H1","H4"]
    for tf in tfs:
        for filt in FILTERS:
            for ex in EXITS:
                for dr in DIRS:
                    combos.append((fname,tf,filt,ex,dr))
print("combo space:",len(combos),flush=True)

# ---------- C core ----------
C_SRC=r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
// args: sig.bin o.bin h.bin l.bin c.bin atr.bin dayidx.bin nstrat nbars ndays splitbar out.bin daily.bin
// sig: int8 [nstrat][nbars] final direction per bar (signal at close of bar i, trade from i+1 open)
// exit type encoded per strategy in exits.bin int8; simulate all
int main(int argc,char**argv){
  FILE*f;
  int nstrat=atoi(argv[8]), nbars=atoi(argv[9]), ndays=atoi(argv[10]), split=atoi(argv[11]);
  signed char*sig=malloc((size_t)nstrat*nbars);
  f=fopen(argv[1],"rb"); fread(sig,1,(size_t)nstrat*nbars,f); fclose(f);
  double*o=malloc(nbars*8),*h=malloc(nbars*8),*l=malloc(nbars*8),*c=malloc(nbars*8),*at=malloc(nbars*8);
  const char*names[5]={argv[2],argv[3],argv[4],argv[5],argv[6]};
  double*arrs[5]={o,h,l,c,at};
  for(int k=0;k<5;k++){f=fopen(names[k],"rb");fread(arrs[k],8,nbars,f);fclose(f);}
  int*day=malloc(nbars*4); f=fopen(argv[7],"rb"); fread(day,4,nbars,f); fclose(f);
  signed char*exits=malloc(nstrat); f=fopen(argv[12],"rb"); fread(exits,1,nstrat,f); fclose(f);
  // out per strat: trades, wins, gross_win, gross_loss, net, maxdd (full); then IS net/pf parts, OOS
  // layout 16 doubles: ntr,win,gw,gl,net,maxdd, is_ntr,is_gw,is_gl,is_net, oos_ntr,oos_gw,oos_gl,oos_net, worst_trade, best_trade
  double*out=calloc((size_t)nstrat*16,8);
  float*daily=calloc((size_t)nstrat*ndays,4);
  const double COST=0.48; // price units per round trip
  for(int s=0;s<nstrat;s++){
    signed char*sg=sig+(size_t)s*nbars; int ex=exits[s];
    double*O=out+(size_t)s*16; float*D=daily+(size_t)s*ndays;
    int pos=0; double entry=0, stop=0, tp=0, extreme=0, atr0=0; int entry_bar=0; double frac=1.0; int half_done=0;
    double equity=0, peak=0, maxdd=0;
    for(int i=0;i<nbars;i++){
      int want = (i>0)? sg[i-1]:0; // signal from prev close, act at open i
      if(pos!=0 && want!=pos){
        double px=o[i]; double pnl=(px-entry)*pos*2.0*frac - COST*2.0*frac;
        // record
        O[0]++; if(pnl>0){O[1]++;O[2]+=pnl;}else O[3]+=-pnl; O[4]+=pnl;
        if(pnl<O[14])O[14]=pnl; if(pnl>O[15])O[15]=pnl;
        int base = entry_bar<split?6:10; O[base]++; if(pnl>0)O[base+1]+=pnl; else O[base+2]+=-pnl; O[base+3]+=pnl;
        equity+=pnl; if(equity>peak)peak=equity; if(peak-equity>maxdd)maxdd=peak-equity;
        D[day[i]]+=pnl; pos=0; frac=1.0; half_done=0;
      }
      if(pos==0 && want!=0){
        pos=want; entry=o[i]; atr0=at[i-1]>0?at[i-1]:at[i]; entry_bar=i; frac=1.0; half_done=0;
        stop=entry-pos*2.0*atr0; tp=entry+pos*4.0*atr0; extreme=entry;
      }
      if(pos!=0){
        // intrabar exits
        double exit_px=0; int do_exit=0; double exit_frac=frac;
        if(pos==1){ if(o[i]<=stop){exit_px=o[i];do_exit=1;} else if(l[i]<=stop){exit_px=stop;do_exit=1;} }
        else { if(o[i]>=stop){exit_px=o[i];do_exit=1;} else if(h[i]>=stop){exit_px=stop;do_exit=1;} }
        if(!do_exit && ex==4){ // target2r
          if(pos==1 && h[i]>=tp){exit_px=tp;do_exit=1;}
          if(pos==-1 && l[i]<=tp){exit_px=tp;do_exit=1;}
        }
        if(!do_exit && ex==3 && !half_done){ // tiered: adverse 1ATR half out
          double lvl=entry-pos*1.0*atr0;
          if((pos==1&&l[i]<=lvl)||(pos==-1&&h[i]>=lvl)){
            double pnl=(lvl-entry)*pos*2.0*0.5 - COST*2.0*0.5;
            O[0]++; if(pnl>0){O[1]++;O[2]+=pnl;}else O[3]+=-pnl; O[4]+=pnl;
            int base=entry_bar<split?6:10; O[base]++; if(pnl>0)O[base+1]+=pnl; else O[base+2]+=-pnl; O[base+3]+=pnl;
            equity+=pnl; if(equity>peak)peak=equity; if(peak-equity>maxdd)maxdd=peak-equity;
            D[day[i]]+=pnl; frac=0.5; half_done=1;
          }
        }
        if(do_exit){
          double pnl=(exit_px-entry)*pos*2.0*exit_frac - COST*2.0*exit_frac;
          O[0]++; if(pnl>0){O[1]++;O[2]+=pnl;}else O[3]+=-pnl; O[4]+=pnl;
          if(pnl<O[14])O[14]=pnl; if(pnl>O[15])O[15]=pnl;
          int base=entry_bar<split?6:10; O[base]++; if(pnl>0)O[base+1]+=pnl; else O[base+2]+=-pnl; O[base+3]+=pnl;
          equity+=pnl; if(equity>peak)peak=equity; if(peak-equity>maxdd)maxdd=peak-equity;
          D[day[i]]+=pnl; pos=0; frac=1.0; half_done=0;
          // no re-entry same bar
        } else {
          // update trailing / breakeven at bar close
          if(pos==1) extreme=fmax(extreme,h[i]); else extreme=fmin(extreme,l[i]);
          if(ex==1){ double ns=extreme-pos*2.0*atr0; if(pos==1)stop=fmax(stop,ns); else stop=fmin(stop,ns); }
          if(ex==2){ if((c[i]-entry)*pos>=1.0*atr0){ if(pos==1)stop=fmax(stop,entry); else stop=fmin(stop,entry);} }
        }
      }
    }
    if(pos!=0){ // force close last close
      double px=c[nbars-1]; double pnl=(px-entry)*pos*2.0*frac - COST*2.0*frac;
      O[0]++; if(pnl>0){O[1]++;O[2]+=pnl;}else O[3]+=-pnl; O[4]+=pnl;
      int base=entry_bar<split?6:10; O[base]++; if(pnl>0)O[base+1]+=pnl; else O[base+2]+=-pnl; O[base+3]+=pnl;
      equity+=pnl; if(equity>peak)peak=equity; if(peak-equity>maxdd)maxdd=peak-equity;
      D[day[nbars-1]]+=pnl;
    }
    O[5]=-maxdd;
  }
  f=fopen(argv[13],"wb"); fwrite(out,8,(size_t)nstrat*16,f); fclose(f);
  f=fopen(argv[14],"wb"); fwrite(daily,4,(size_t)nstrat*ndays,f); fclose(f);
  return 0;
}
"""
tmp="/tmp/massgen"; os.makedirs(tmp,exist_ok=True)
open(f"{tmp}/core.c","w").write(C_SRC)
subprocess.run(["gcc","-O3","-o",f"{tmp}/core",f"{tmp}/core.c","-lm"],check=True)

def run_dataset(name,df,combos_tf):
    """combos_tf: list of combo tuples with this tf. Returns stats array + daily pnl."""
    ds=DS(df); n=ds.n
    days=pd.factorize(ds.date)[0].astype(np.int32); ndays=int(days.max())+1
    # precompute family signals + filters
    fam_sig={}
    for fname in set(c[0] for c in combos_tf):
        try: fam_sig[fname]=FAM[fname](ds).astype(np.int8)
        except Exception as e:
            print("fam fail",fname,e); fam_sig[fname]=np.zeros(n,dtype=np.int8)
    filt_mask={
        "none": None,
        "cloud": ds.cloud_dir(0.0),
        "cloud_hyst": ds.cloud_dir(0.5),
        "always_in": ds.ai,
        "adx20": np.where(ds.adx>20,1,0).astype(np.int8),  # 1=allow
    }
    sig=np.zeros((len(combos_tf),n),dtype=np.int8)
    exits=np.zeros(len(combos_tf),dtype=np.int8)
    for i,(fname,tf,filt,ex,dr) in enumerate(combos_tf):
        s=fam_sig[fname].copy()
        fm=filt_mask[filt]
        if filt in ("cloud","cloud_hyst","always_in"):
            s=np.where(s==fm,s,0).astype(np.int8)
        elif filt=="adx20":
            s=np.where(fm==1,s,0).astype(np.int8)
        if dr=="long": s=np.where(s>0,s,0).astype(np.int8)
        elif dr=="short": s=np.where(s<0,s,0).astype(np.int8)
        sig[i]=s; exits[i]=EXITS.index(ex)
    for nm,arr,dt in [("sig",sig,np.int8),("o",ds.o,np.float64),("h",ds.h,np.float64),
                      ("l",ds.l,np.float64),("c",ds.c,np.float64),("atr",ds.atr,np.float64),
                      ("day",days,np.int32),("exits",exits,np.int8)]:
        arr.astype(dt).tofile(f"{tmp}/{name}_{nm}.bin")
    split=int(n*0.7)
    subprocess.run([f"{tmp}/core",f"{tmp}/{name}_sig.bin",f"{tmp}/{name}_o.bin",f"{tmp}/{name}_h.bin",
                    f"{tmp}/{name}_l.bin",f"{tmp}/{name}_c.bin",f"{tmp}/{name}_atr.bin",
                    f"{tmp}/{name}_day.bin",str(len(combos_tf)),str(n),str(ndays),str(split),
                    f"{tmp}/{name}_exits.bin",f"{tmp}/{name}_out.bin",f"{tmp}/{name}_daily.bin"],check=True)
    out=np.fromfile(f"{tmp}/{name}_out.bin",dtype=np.float64).reshape(-1,16)
    daily=np.fromfile(f"{tmp}/{name}_daily.bin",dtype=np.float32).reshape(len(combos_tf),ndays)
    print(name,"done",len(combos_tf),"combos bars",n,f"{time.time()-t0:.0f}s",flush=True)
    return out,daily

results={}  # combo -> {dataset: stats row}
daily_long={}  # combo -> daily pnl on long (H1/H4) for clustering
for tf in ["M15","H1","H4"]:
    ctf=[c for c in combos if c[1]==tf]
    out_main,daily_main=run_dataset(f"main_{tf}",DATASETS[f"main_{tf}"][0],ctf)
    if tf in ("H1","H4"):
        out_long,daily_long_arr=run_dataset(f"long_{tf}",DATASETS[f"long_{tf}"][0],ctf)
    else:
        out_long=None; daily_long_arr=None
    for i,c in enumerate(ctf):
        results[c]={"main":out_main[i],"long":(out_long[i] if out_long is not None else None)}
        if daily_long_arr is not None: daily_long[c]=daily_long_arr[i]

def pf(gw,gl): return float(gw/gl) if gl>0 else (999.0 if gw>0 else 0.0)
records=[]
for c in combos:
    fname,tf,filt,ex,dr=c
    m=results[c]["main"]; lg=results[c]["long"]
    rec={"id":f"{fname}|{tf}|{filt}|{ex}|{dr}","family":fname,"tf":tf,"filter":filt,"exit":ex,"dir":dr,
         "main":{"trades":int(m[0]),"winrate":round(float(m[1]/m[0]),3) if m[0] else 0,
                 "pf":round(pf(m[2],m[3]),3),"net":round(float(m[4]),1),"maxdd":round(float(m[5]),1),
                 "is_pf":round(pf(m[7],m[8]),3),"oos_pf":round(pf(m[11],m[12]),3),"oos_net":round(float(m[13]),1)}}
    if lg is not None:
        rec["long"]={"trades":int(lg[0]),"winrate":round(float(lg[1]/lg[0]),3) if lg[0] else 0,
                     "pf":round(pf(lg[2],lg[3]),3),"net":round(float(lg[4]),1),"maxdd":round(float(lg[5]),1),
                     "is_pf":round(pf(lg[7],lg[8]),3),"is_net":round(float(lg[9]),1),
                     "oos_pf":round(pf(lg[11],lg[12]),3),"oos_net":round(float(lg[13]),1),
                     "worst":round(float(lg[14]),1),"best":round(float(lg[15]),1)}
        gate = rec["long"]["is_pf"]>=1.0 and rec["long"]["pf"]>=1.1 and rec["long"]["trades"]>=30
        rec["evidence"]="core-candidate" if gate else ("observe" if rec["long"]["pf"]>=1.0 else "C")
    else:
        rec["long"]=None
        rec["evidence"]="observe-m15-nolong" if rec["main"]["pf"]>=1.1 else "C"
    records.append(rec)

passed=[r for r in records if r["evidence"]=="core-candidate"]
print(f"total {len(records)} passed gate {len(passed)}",flush=True)

# ---------- clustering on long daily pnl (H1/H4 combos) ----------
keys=[c for c in combos if c in daily_long]
# align daily lengths: H1 ndays vs H4 ndays differ slightly; pad to max with 0 (same calendar span approx)
maxd=max(len(daily_long[k]) for k in keys)
X=np.zeros((len(keys),maxd),dtype=np.float32)
for i,k in enumerate(keys): X[i,:len(daily_long[k])]=daily_long[k]
mu=X.mean(1,keepdims=True); sd=X.std(1,keepdims=True); sd[sd==0]=1
Z=((X-mu)/sd).astype(np.float32)
# greedy clustering corr>0.8, order by long PF desc
order=sorted(range(len(keys)),key=lambda i:-records[combos.index(keys[i])]["long"]["pf"] if False else 0)
rec_by_id={r["id"]:r for r in records}
order=sorted(range(len(keys)),key=lambda i:-rec_by_id["|".join(keys[i])]["long"]["pf"])
assigned=np.full(len(keys),-1); clusters=[]
for idx in order:
    if assigned[idx]>=0: continue
    cid=len(clusters); clusters.append([idx]); assigned[idx]=cid
    # corr of idx vs all unassigned
    corr=(Z@Z[idx])/maxd
    for j in order:
        if assigned[j]<0 and corr[j]>0.8:
            assigned[j]=cid; clusters[cid].append(j)
print(f"clusters(corr>0.8) among {len(keys)} long-tested: {len(clusters)}",flush=True)
# passed-only clusters
passed_keys=set(r["id"] for r in passed)
passed_clusters=set()
for cid,members in enumerate(clusters):
    if any("|".join(keys[m]) in passed_keys for m in members): passed_clusters.add(cid)
print(f"clusters containing >=1 gate-passer: {len(passed_clusters)}",flush=True)
for cid,members in enumerate(clusters):
    rep=keys[members[0]]
    rec_by_id["|".join(rep)]["cluster_rep"]=True
    for m in members: rec_by_id["|".join(keys[m])]["cluster"]=cid

top=sorted(passed,key=lambda r:-r["long"]["pf"])[:20]
summary={"generated":len(records),"families":len(FAM),"combo_space":len(combos),
         "passed_gate":len(passed),"long_tested":len(keys),
         "independent_clusters_corr08":len(clusters),
         "passed_clusters":len(passed_clusters),
         "by_tf":{tf:sum(1 for r in records if r['tf']==tf) for tf in ["M15","H1","H4"]},
         "passed_by_family":{}}
for r in passed:
    summary["passed_by_family"][r["family"]]=summary["passed_by_family"].get(r["family"],0)+1
summary["passed_by_family"]=dict(sorted(summary["passed_by_family"].items(),key=lambda x:-x[1]))

with open(f"{HR}/micro-strategy-mass-20261209.json","w") as f:
    json.dump({"generated_at":datetime.now(timezone.utc).isoformat(),
               "caliber":"信号收线确认/次根开盘/硬止损2ATR/手续费0.36U+点差0.30/0.02手每点2U/IS70-OOS30",
               "summary":summary,"strategies":records},f,ensure_ascii=False)
print(json.dumps(summary,ensure_ascii=False,indent=1))
print("TOP20 passed:")
for r in top: print(r["id"],"longPF",r["long"]["pf"],"IS",r["long"]["is_pf"],"OOS",r["long"]["oos_pf"],
                      "net",r["long"]["net"],"dd",r["long"]["maxdd"],"trades",r["long"]["trades"],
                      "mainPF",r["main"]["pf"])
print(f"elapsed {time.time()-t0:.0f}s")
