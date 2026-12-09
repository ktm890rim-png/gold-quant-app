#!/usr/bin/env python3
"""策略挖掘流水线 2026-12-09 第一轮: 16个新思路, 思路级独立重写.
口径(预先写死, 不调参): 信号在bar收盘产生, 下一bar开盘执行; 硬止损2*ATR14(信号bar);
0.02手=$2/点; 成本/笔=手续费0.36U+点差0.30点*2U=0.96U; 主样本XAUUSD M5(35756根),
长数据H1(11463根); IS=前70% bar, OOS=后30%(按入场bar分); 证据门: 长数据IS PF>=1.0
且全样本PF>=1.1且长数据笔数>=30. 变体: base/cloud/cloud+always/cloud+hyst0.5/cloud+staged
(分级止损=逆向1ATR先平半仓), 共16*5=80次试验, 选择偏差如实披露, 入册只进watch待审核中心裁决.
"""
import csv, json, math
from datetime import datetime

def load(path):
    rows=[]
    with open(path) as f:
        for r in csv.DictReader(f):
            rows.append((datetime.fromisoformat(r['time']),float(r['open']),float(r['high']),float(r['low']),float(r['close'])))
    return rows
MAIN=load('/home/hatch/workspace/mt5-trader/data/XAUUSD_M5_fresh_20261123.csv')
LONG=load('/home/hatch/workspace/mt5-trader/data/XAUUSD_H1.csv')

def ema(x,n):
    k=2/(n+1); out=[x[0]]
    for v in x[1:]: out.append(out[-1]+k*(v-out[-1]))
    return out
def sma(x,n):
    out=[None]*len(x); s=0.0
    for i,v in enumerate(x):
        if v is None: continue
        s+=v
        if i>=n and x[i-n] is not None: s-=x[i-n]
        if i>=n-1 and all(x[j] is not None for j in range(i-n+1,i+1)): out[i]=s/n
    return out
def wma(x,n):
    out=[None]*len(x); w=n*(n+1)/2
    for i in range(n-1,len(x)):
        if all(v is not None for v in x[i-n+1:i+1]):
            out[i]=sum(x[i-n+1+j]*(j+1) for j in range(n))/w
    return out
def atr(H,L,C,n=14):
    out=[None]*len(C); tr=[H[0]-L[0]]
    for i in range(1,len(C)): tr.append(max(H[i]-L[i],abs(H[i]-C[i-1]),abs(L[i]-C[i-1])))
    a=sum(tr[:n])/n; out[n-1]=a
    for i in range(n,len(C)):
        a=(a*(n-1)+tr[i])/n; out[i]=a
    return out
def rsi(C,n):
    out=[None]*len(C)
    if len(C)<=n: return out
    g=l=0.0
    for i in range(1,n+1):
        d=C[i]-C[i-1]; g+=max(d,0); l+=max(-d,0)
    g/=n; l/=n; out[n]=100-100/(1+g/max(l,1e-9))
    for i in range(n+1,len(C)):
        d=C[i]-C[i-1]; g=(g*(n-1)+max(d,0))/n; l=(l*(n-1)+max(-d,0))/n
        out[i]=100-100/(1+g/max(l,1e-9))
    return out

class D:
    def __init__(s,bars):
        s.t=[b[0] for b in bars]; s.O=[b[1] for b in bars]; s.H=[b[2] for b in bars]
        s.L=[b[3] for b in bars]; s.C=[b[4] for b in bars]; s.n=len(bars)
        s.atr=atr(s.H,s.L,s.C)
        def mid(n):
            out=[None]*s.n
            for i in range(n-1,s.n): out[i]=(max(s.H[i-n+1:i+1])+min(s.L[i-n+1:i+1]))/2
            return out
        ten,kij,senB=mid(9),mid(26),mid(52)
        s.cloud_top=[None]*s.n; s.cloud_bot=[None]*s.n
        for i in range(s.n):
            j=i-26
            if j>=0 and ten[j] and kij[j] and senB[j]:
                a=(ten[j]+kij[j])/2; b=senB[j]
                s.cloud_top[i]=max(a,b); s.cloud_bot[i]=min(a,b)
        e20=ema(s.C,20); s.always=[0]*s.n
        for i in range(1,s.n):
            if s.C[i]>e20[i] and e20[i]>e20[i-1]: s.always[i]=1
            elif s.C[i]<e20[i] and e20[i]<e20[i-1]: s.always[i]=-1

def run(d,sig,stop_mult=2.0,staged=False):
    trades=[]; pos=0; entry=stop=0.0; entry_i=0; remain=1.0; half=False
    def close(i,px,frac=None):
        nonlocal remain
        f=remain if frac is None else frac
        trades.append((entry_i,i,(px-entry)*pos*2*f-0.96*f)); remain-=f
    for i in range(d.n-1):
        if pos!=0:
            # 硬止损: 跳空越过止损按开盘价成交(更差), 否则止损价
            if pos>0 and d.L[i]<=stop: close(i,min(stop,d.O[i])); pos=0
            elif pos<0 and d.H[i]>=stop: close(i,max(stop,d.O[i])); pos=0
            elif staged and not half and d.atr[i] and (entry-d.C[i])*pos>=1.0*d.atr[i]:
                close(i,d.C[i],0.5); half=True
        want=sig[i]
        if want!=pos:
            px=d.O[i+1]
            if pos!=0: close(i+1,px); pos=0
            if want!=0 and d.atr[i]:
                pos=want; entry=px; entry_i=i+1; remain=1.0; half=False
                stop=px-want*stop_mult*d.atr[i]
    if pos!=0: close(d.n-1,d.C[-1])
    return trades

def stats(trades,split_i):
    def agg(ts):
        if not ts: return dict(trades=0,pf=0.0,net=0.0,maxdd=0.0)
        gp=sum(p for _,_,p in ts if p>0); gl=-sum(p for _,_,p in ts if p<0)
        eq=peak=dd=0.0
        for _,_,p in sorted(ts,key=lambda x:x[1]):
            eq+=p; peak=max(peak,eq); dd=min(dd,eq-peak)
        return dict(trades=len(ts),pf=round(gp/gl,3) if gl else 99.0,
                    net=round(sum(p for _,_,p in ts),1),maxdd=round(dd,1))
    r=agg(trades)
    r['is']=agg([t for t in trades if t[0]<split_i])
    r['oos']=agg([t for t in trades if t[0]>=split_i])
    return r

# ---- 16个新信号: sig[i]=收盘i时目标方向 ----
def s_coppock(d):  # WMA10(ROC14+ROC11)>0, 原版月线参数直译到当前周期(适配声明)
    roc=[None]*d.n
    for i in range(14,d.n): roc[i]=100*(d.C[i]/d.C[i-14]-1)+100*(d.C[i]/d.C[i-11]-1)
    cp=wma(roc,10)
    return [0 if v is None else (1 if v>0 else -1) for v in cp]
def s_vortex(d,n=14):
    sig=[0]*d.n; trend=0
    vm_p=[0.0]*d.n; vm_m=[0.0]*d.n; tr=[0.0]*d.n
    for i in range(1,d.n):
        vm_p[i]=abs(d.H[i]-d.L[i-1]); vm_m[i]=abs(d.L[i]-d.H[i-1])
        tr[i]=max(d.H[i]-d.L[i],abs(d.H[i]-d.C[i-1]),abs(d.L[i]-d.C[i-1]))
    for i in range(n,d.n):
        s_tr=sum(tr[i-n+1:i+1])
        if s_tr>0:
            vip=sum(vm_p[i-n+1:i+1])/s_tr; vim=sum(vm_m[i-n+1:i+1])/s_tr
            trend=1 if vip>vim else -1
        sig[i]=trend
    return sig
def s_aroon(d,n=25):
    sig=[0]*d.n
    for i in range(n,d.n):
        hh=d.H[i-n:i+1]; ll=d.L[i-n:i+1]
        up=100*(n-(n-hh.index(max(hh))))/n; dn=100*(n-(n-ll.index(min(ll))))/n
        sig[i]=1 if up>dn else (-1 if dn>up else 0)
    return sig
def s_ultimate(d):  # UO 7/14/28 权重4/2/1, >50多 <50空
    bp=[0.0]*d.n; tr=[0.0]*d.n
    for i in range(1,d.n):
        lo=min(d.L[i],d.C[i-1]); hi=max(d.H[i],d.C[i-1])
        bp[i]=d.C[i]-lo; tr[i]=hi-lo
    sig=[0]*d.n
    for i in range(28,d.n):
        def avg(n):
            t=sum(tr[i-n+1:i+1]); return sum(bp[i-n+1:i+1])/t if t else 0.5
        uo=100*(4*avg(7)+2*avg(14)+avg(28))/7
        sig[i]=1 if uo>50 else -1
    return sig
def s_ao(d):
    mid=[(d.H[i]+d.L[i])/2 for i in range(d.n)]
    f,s=sma(mid,5),sma(mid,34)
    return [0 if f[i] is None or s[i] is None else (1 if f[i]>s[i] else -1) for i in range(d.n)]
def s_alligator(d):  # SMMA中价 13/8/5 位移8/5/3, 因果取位移前值; 唇>齿>颌多, 反之空, 纠缠0
    mid=[(d.H[i]+d.L[i])/2 for i in range(d.n)]
    def smma(x,n):
        out=[None]*len(x); out[n-1]=sum(x[:n])/n
        for i in range(n,len(x)): out[i]=(out[i-1]*(n-1)+x[i])/n
        return out
    jaw,teeth,lips=smma(mid,13),smma(mid,8),smma(mid,5)
    sig=[0]*d.n
    for i in range(d.n):
        j,t,l=i-8,i-5,i-3
        if j>=0 and jaw[j] and teeth[t] and lips[l]:
            if lips[l]>teeth[t]>jaw[j]: sig[i]=1
            elif lips[l]<teeth[t]<jaw[j]: sig[i]=-1
    return sig
def s_fractal(d):  # 5根分形确认后(滞后2根)收盘破最近分形高/低
    sig=[0]*d.n; trend=0; up_f=dn_f=None
    for i in range(4,d.n):
        c=i-2
        if d.H[c]==max(d.H[c-2:c+3]): up_f=d.H[c]
        if d.L[c]==min(d.L[c-2:c+3]): dn_f=d.L[c]
        if up_f and d.C[i]>up_f: trend=1
        elif dn_f and d.C[i]<dn_f: trend=-1
        sig[i]=trend
    return sig
def s_gann_hilo(d,n=10):
    sh,sl=sma(d.H,n),sma(d.L,n); sig=[0]*d.n; trend=0
    for i in range(d.n):
        if sh[i] and sl[i]:
            if d.C[i]>sh[i]: trend=1
            elif d.C[i]<sl[i]: trend=-1
        sig[i]=trend
    return sig
def s_heikin(d):  # HA收-开 差值EMA3平滑符号
    ha_o=[(d.O[0]+d.C[0])/2]; diff=[]
    for i in range(d.n):
        ha_c=(d.O[i]+d.H[i]+d.L[i]+d.C[i])/4
        if i>0: ha_o.append((ha_o[-1]+prev_c)/2)
        diff.append(ha_c-ha_o[i]); prev_c=ha_c
    e=ema(diff,3)
    return [1 if v>0 else -1 for v in e]
def s_kst(d):  # Pring: ROC10/15/20/30 各SMA10/10/10/15 权重1/2/3/4, 与9期信号线比
    comps=[]
    for rn,sn,w in [(10,10,1),(15,10,2),(20,10,3),(30,15,4)]:
        roc=[None]*d.n
        for i in range(rn,d.n): roc[i]=100*(d.C[i]/d.C[i-rn]-1)
        comps.append((sma(roc,sn),w))
    kst=[None]*d.n
    for i in range(d.n):
        if all(c[0][i] is not None for c in comps):
            kst[i]=sum(c[0][i]*c[1] for c in comps)
    sigl=sma(kst,9)
    return [0 if kst[i] is None or sigl[i] is None else (1 if kst[i]>sigl[i] else -1) for i in range(d.n)]
def s_trix(d,n=15):  # 三重EMA的1期变化率符号
    e1=ema(d.C,n); e2=ema(e1,n); e3=ema(e2,n)
    return [0]+[1 if e3[i]>e3[i-1] else -1 for i in range(1,d.n)]
def s_rsi2(d):  # Connors RSI2 对称适配: 趋势侧极端超卖/超买进, 回到SMA5出
    r=rsi(d.C,2); s200,s5=sma(d.C,200),sma(d.C,5); sig=[0]*d.n; pos=0
    for i in range(d.n):
        if pos==0 and r[i] is not None and s200[i]:
            if r[i]<10 and d.C[i]>s200[i]: pos=1
            elif r[i]>90 and d.C[i]<s200[i]: pos=-1
        elif pos==1 and s5[i] and d.C[i]>s5[i]: pos=0
        elif pos==-1 and s5[i] and d.C[i]<s5[i]: pos=0
        sig[i]=pos
    return sig
def s_ibs(d):  # IBS<0.2多/>0.8空(对称适配, 原版多头股票), 反向极端出
    sig=[0]*d.n; pos=0
    for i in range(d.n):
        rng=d.H[i]-d.L[i]; ibs=(d.C[i]-d.L[i])/rng if rng>0 else 0.5
        if pos==0:
            if ibs<0.2: pos=1
            elif ibs>0.8: pos=-1
        elif pos==1 and ibs>0.8: pos=0
        elif pos==-1 and ibs<0.2: pos=0
        sig[i]=pos
    return sig
def s_intraday_mom(d):  # Gao et al.适配: 纽约首小时(13UTC bar)方向 -> 末段20UTC bar持有1根
    sig=[0]*d.n; first_dir={}
    for i in range(d.n):
        if d.t[i].hour==13 and i>0:
            first_dir[d.t[i].date()]=1 if d.C[i]>d.C[i-1] else -1
        if d.t[i].hour==19 and d.t[i].date() in first_dir:
            sig[i]=first_dir[d.t[i].date()]
    return sig
def s_linreg(d,n=50):  # 线性回归斜率方向 + R2>0.3门
    sig=[0]*d.n; xs=list(range(n)); mx=sum(xs)/n; sxx=sum((x-mx)**2 for x in xs)
    for i in range(n-1,d.n):
        ys=d.C[i-n+1:i+1]; my=sum(ys)/n
        slope=sum((xs[j]-mx)*(ys[j]-my) for j in range(n))/sxx
        ss_tot=sum((y-my)**2 for y in ys)
        ss_res=sum((ys[j]-(my+slope*(xs[j]-mx)))**2 for j in range(n))
        r2=1-ss_res/ss_tot if ss_tot>0 else 0
        sig[i]=(1 if slope>0 else -1) if r2>0.3 else 0
    return sig
def s_zscore(d,n=20):  # z>2空/z<-2多, 回到0出
    m=sma(d.C,n); sig=[0]*d.n; pos=0
    for i in range(n-1,d.n):
        sd=math.sqrt(sum((x-m[i])**2 for x in d.C[i-n+1:i+1])/n)
        z=(d.C[i]-m[i])/sd if sd>0 else 0
        if pos==0:
            if z<-2: pos=1
            elif z>2: pos=-1
        elif pos==1 and z>=0: pos=0
        elif pos==-1 and z<=0: pos=0
        sig[i]=pos
    return sig

STRATS=[
 ('mine_coppock','momentum','Coppock WMA10(ROC14+ROC11)>0多<0空(月线参数直译适配)','Coppock 1962 Barron\'s; 搜索核实公式',s_coppock),
 ('mine_vortex14','trend','Vortex VI+>VI-多,反之空(14)','Botes & Siepman Vortex; 搜索核实概念',s_vortex),
 ('mine_aroon25','trend','Aroon25 Up>Down多,反之空','Tushar Chande Aroon; 搜索核实概念',s_aroon),
 ('mine_ultimate','momentum','Ultimate Oscillator 7/14/28权重4/2/1 >50多<50空','Larry Williams UO; 通用公式未逐页核实',s_ultimate),
 ('mine_ao','momentum','Awesome Oscillator SMA5-SMA34中价 >0多<0空','Bill Williams Trading Chaos 1995; 搜索核实公式',s_ao),
 ('mine_alligator','trend','Williams Alligator唇>齿>颌多,反序空,纠缠空仓','Bill Williams; 搜索核实参数13/8/5位移8/5/3',s_alligator),
 ('mine_fractal','breakout','Williams分形(确认滞后2根)收盘突破最近分形','Bill Williams Fractals; 搜索核实定义',s_fractal),
 ('mine_gann_hilo','trend','Gann HiLo Activator SMA10高/低突破翻转','TradingView公开指标思想; 搜索核实逻辑',s_gann_hilo),
 ('mine_heikin','trend','Heikin Ashi收-开差EMA3平滑符号','经典HA蜡烛; 通用公式未逐页核实',s_heikin),
 ('mine_kst','momentum','KST四周期ROC加权 vs 9期信号线','Martin Pring 1992 TASC; 搜索核实公式',s_kst),
 ('mine_trix','momentum','TRIX三重EMA15变化率符号','Jack Hutson TRIX; 搜索核实概念',s_trix),
 ('mine_rsi2','mean_reversion','Connors RSI2<10且价>SMA200多,>90且价<SMA200空,回SMA5出(对称适配)','Connors & Alvarez 2008; 搜索核实规则',s_rsi2),
 ('mine_ibs','mean_reversion','IBS<0.2多/>0.8空,反向极端出(对称适配)','Pagonidis 2014 IBS; 搜索核实定义',s_ibs),
 ('mine_intraday_mom','session','日内动量:纽约首小时方向持有20UTC一根(适配)','Gao/Han/Li/Zhou JFE 2018; 搜索核实论文',s_intraday_mom),
 ('mine_linreg50','trend','50根线性回归斜率方向+R2>0.3门','经典回归通道思想; 通用方法',s_linreg),
 ('mine_zscore20','mean_reversion','Z-score20 |z|>2反向进,回0出','经典统计套利z-score; 通用方法',s_zscore),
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

VARIANTS=[
 ('base',lambda d,s:s,False),
 ('cloud',lambda d,s:cloud_gate(d,s),False),
 ('cloud+always',lambda d,s:always_gate(d,cloud_gate(d,s)),False),
 ('cloud+hyst0.5',lambda d,s:cloud_gate(d,s,0.5),False),
 ('cloud+staged',lambda d,s:cloud_gate(d,s),True),
]

dm,dl=D(MAIN),D(LONG)
results=[]
for sid,fam,desc,src,fn in STRATS:
    variants={}
    for name,tr,staged in VARIANTS:
        variants[name]={
          'main_m5':stats(run(dm,tr(dm,fn(dm)),staged=staged),int(dm.n*0.7)),
          'long_h1':stats(run(dl,tr(dl,fn(dl)),staged=staged),int(dl.n*0.7)),
        }
    passed=[(v['long_h1']['pf'],k) for k,v in variants.items()
            if v['long_h1']['is']['pf']>=1.0 and v['long_h1']['pf']>=1.1 and v['long_h1']['trades']>=30]
    best=max(passed)[1] if passed else None
    results.append(dict(id=sid,family=fam,rule=desc,source=src,variants=variants,best_passing=best))
    b=variants['base']
    print(f"{sid:20s} base mainPF={b['main_m5']['pf']}({b['main_m5']['trades']}) longPF={b['long_h1']['pf']} IS={b['long_h1']['is']['pf']} OOS={b['long_h1']['oos']['pf']}({b['long_h1']['trades']}) pass={best}")

out=dict(date='2026-12-09',round=1,
  params=dict(lot=0.02,usd_per_point=2,cost_per_trade_U=0.96,fee_U=0.36,spread_points=0.30,
              hard_stop='2*ATR14',exec='next bar open',split='IS first 70% bars / OOS last 30% by entry bar',
              main=f"XAUUSD M5 {dm.n} bars {dm.t[0]}..{dm.t[-1]}",
              long=f"XAUUSD H1 {dl.n} bars {dl.t[0]}..{dl.t[-1]}",
              gate='long IS PF>=1.0 and long full PF>=1.1 and long trades>=30',
              trials=len(STRATS)*len(VARIANTS)),
  strategies=results)
json.dump(out,open('strategy-mining-20261209-r1.json','w'),ensure_ascii=False,indent=1)
print('saved strategy-mining-20261209-r1.json')
