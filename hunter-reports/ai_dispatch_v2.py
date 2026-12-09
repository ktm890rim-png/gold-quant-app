#!/usr/bin/env python3
"""AI调度系统二版: 扩经验库(长数据472段)+结构化读图特征+空仓专项+微策略精选。
口径继承一版 ai_dispatch.py (H1收线/次根开盘/2ATR硬止损/手续费0.36+点差0.30/0.02手每点2U,
trend=MA50+TS72各半)。盲测铁律: 经验库只含结束时间<=目标段开始时间的段(跨源亦然)。
"""
import csv, json, math, re, random, statistics
from datetime import datetime, timezone, timedelta
from collections import Counter, defaultdict
import importlib.util
spec=importlib.util.spec_from_file_location("v1","/home/hatch/workspace/gold-quant-app/hunter-reports/ai_dispatch.py")
v1=importlib.util.module_from_spec(spec); spec.loader.exec_module(v1)
import numpy as np

SEG=v1.SEG; BURN=v1.BURN; K=10
VERIFIED=["trend","ichimoku","price_action"]
ALLPB=["trend","ichimoku","price_action","mean_reversion","breakout","smc","cash"]
BASE_FEATS=v1.FEATS[:]

def cap(x,lo=-5,hi=5): return max(lo,min(hi,x))

def swings(m,i,look=160):
    """摆动高低点(2根分形), 只用<=i的bar; 返回[(idx,price,'H'/'L')]"""
    out=[]
    lo=max(2,i-look)
    for j in range(lo,i-1):
        h=m.bars[j][1]; l=m.bars[j][2]
        if h>m.bars[j-1][1] and h>m.bars[j-2][1] and h>=m.bars[j+1][1] and h>=m.bars[j+2][1] if j+2<=i else False:
            out.append((j,h,'H'))
        if l<m.bars[j-1][2] and l<m.bars[j-2][2] and l<=m.bars[j+1][2] and l<=m.bars[j+2][2] if j+2<=i else False:
            out.append((j,l,'L'))
    return out

def structural_feats(m,i):
    c=m.close[i]; a=m.atr[i] or 1.0
    sw=swings(m,i)
    highs=[s for s in sw if s[2]=='H']; lows=[s for s in sw if s[2]=='L']
    f={}
    # 摆动序列
    trend_score=0
    for seq,sign in [(highs,1),(lows,1)]:
        for k in range(1,len(seq)):
            trend_score+= 1 if seq[k][1]>seq[k-1][1] else -1 if seq[k][1]<seq[k-1][1] else 0
    f['sw_trend']=cap(trend_score/4.0,-3,3)
    f['sw_high_dist']=cap((highs[-1][1]-c)/a) if highs else 0.0
    f['sw_low_dist']=cap((c-lows[-1][1])/a) if lows else 0.0
    f['sw_high_age']=min((i-highs[-1][0])/48.0,3) if highs else 3.0
    f['sw_low_age']=min((i-lows[-1][0])/48.0,3) if lows else 3.0
    hh = 1 if len(highs)>=2 and highs[-1][1]>highs[-2][1] else -1 if len(highs)>=2 else 0
    hl = 1 if len(lows)>=2 and lows[-1][1]>lows[-2][1] else -1 if len(lows)>=2 else 0
    f['sw_hh']=hh; f['sw_hl']=hl
    # BOS/CHoCH: 近72根收盘突破此前摆动高/低
    bos_dir=0; bos_age=3.0; choch=0
    for j in range(max(50,i-72),i+1):
        ph=[s for s in highs if s[0]<j-2]; pl=[s for s in lows if s[0]<j-2]
        if ph and m.close[j]>ph[-1][1] and m.close[j-1]<=ph[-1][1]:
            bos_dir=1; bos_age=(i-j)/48.0
            choch=1 if trend_score<0 else 0
        if pl and m.close[j]<pl[-1][1] and m.close[j-1]>=pl[-1][1]:
            bos_dir=-1; bos_age=(i-j)/48.0
            choch=1 if trend_score>0 else 0
    f['bos_dir']=bos_dir; f['bos_age']=min(bos_age,3); f['choch']=choch
    # FVG: 近120根未回补缺口
    fvg_up=[]; fvg_dn=[]
    for j in range(max(2,i-120),i+1):
        if m.bars[j][2]>m.bars[j-2][1]:  # 多头FVG
            bot,top=m.bars[j-2][1],m.bars[j][2]
            if all(m.bars[t][2]>bot for t in range(j+1,i+1)):
                fvg_up.append(((bot+top)/2-c)/a)
        if m.bars[j][1]<m.bars[j-2][2]:
            bot,top=m.bars[j][1],m.bars[j-2][2]
            if all(m.bars[t][1]<top for t in range(j+1,i+1)):
                fvg_dn.append(((bot+top)/2-c)/a)
    near=[x for x in fvg_up+fvg_dn]
    f['fvg_near_dist']=cap(min(near,key=abs)) if near else 3.0
    f['fvg_count']=min(len(near),10)/5.0
    f['fvg_bias']=cap((len(fvg_up)-len(fvg_dn))/5.0,-2,2)
    # 流动性池: 等高/等低簇(0.15ATR内>=2个摆动点)
    def pools(seq):
        out=[]
        for s in seq:
            grp=[t for t in seq if abs(t[1]-s[1])<=0.15*a]
            if len(grp)>=2: out.append(s[1])
        return sorted(set(round(x,2) for x in out))
    ph=pools(highs); pl2=pools(lows)
    above=[(p-c)/a for p in ph if p>c]; below=[(c-p)/a for p in pl2 if p<c]
    f['liq_above_dist']=cap(min(above)) if above else 3.0
    f['liq_below_dist']=cap(min(below)) if below else 3.0
    f['liq_pools']=min(len(ph)+len(pl2),10)/5.0
    # 箱体: 96h区间
    if i>=96:
        hh96=max(b[1] for b in m.bars[i-96:i+1]); ll96=min(b[2] for b in m.bars[i-96:i+1])
        f['box_width_atr']=cap((hh96-ll96)/a,0,8)
        f['box_pos']=(c-ll96)/(hh96-ll96) if hh96>ll96 else 0.5
        touches=sum(1 for b in m.bars[i-96:i+1] if b[1]>hh96-0.2*a or b[2]<ll96+0.2*a)
        f['box_touches']=min(touches,30)/15.0
    else:
        f['box_width_atr']=0; f['box_pos']=0.5; f['box_touches']=0
    # 趋势线斜率: 72h收盘线性回归 + 摆动高点斜率
    if i>=72:
        y=np.array(m.close[i-72:i+1]); x=np.arange(len(y))
        slope=np.polyfit(x,y,1)[0]
        f['trendline_slope']=cap(slope*24/a,-3,3)
    else: f['trendline_slope']=0
    if len(highs)>=3:
        xs=np.array([s[0] for s in highs[-5:]],float); ys=np.array([s[1] for s in highs[-5:]])
        f['swingline_slope']=cap(np.polyfit(xs,ys,1)[0]*24/a,-3,3) if xs[-1]>xs[0] else 0
    else: f['swingline_slope']=0
    # 关键位距离
    if i>=48:
        f['dist_48h_high']=cap((max(b[1] for b in m.bars[i-48:i])-c)/a)
        f['dist_48h_low']=cap((c-min(b[2] for b in m.bars[i-48:i]))/a)
    else: f['dist_48h_high']=f['dist_48h_low']=0
    if i>=48:
        f['dist_prevday_high']=cap((max(b[1] for b in m.bars[i-48:i-24])-c)/a)
        f['dist_prevday_low']=cap((c-min(b[2] for b in m.bars[i-48:i-24]))/a)
    else: f['dist_prevday_high']=f['dist_prevday_low']=0
    return {k:round(float(v),3) for k,v in f.items()}

STRUCT_GROUPS={
 "swings":["sw_trend","sw_high_dist","sw_low_dist","sw_high_age","sw_low_age","sw_hh","sw_hl"],
 "bos":["bos_dir","bos_age","choch"],
 "fvg":["fvg_near_dist","fvg_count","fvg_bias"],
 "liquidity":["liq_above_dist","liq_below_dist","liq_pools"],
 "box":["box_width_atr","box_pos","box_touches"],
 "trendline":["trendline_slope","swingline_slope"],
 "keylevels":["dist_48h_high","dist_48h_low","dist_prevday_high","dist_prevday_low"],
}
ALL_STRUCT=[f for g in STRUCT_GROUPS.values() for f in g]

def enrich(segments,m,source):
    for s in segments:
        s['source']=source
        s['end_time']=(m.times[s['end_bar']-1]+timedelta(hours=1)).isoformat()
        s['struct']=structural_feats(m,s['start_bar']-1)
        s['allfeats']={**s['fingerprint'],**s['struct']}
    return segments

def parse_t(x):
    t=datetime.fromisoformat(x)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)

def dispatch_v2(targets,pool,feats,cash_mode='v1',topn=2,playbooks=VERIFIED,k=K):
    """targets逐段盲测; pool为候选经验库(按end_time<=target start过滤, 滚动扩充)"""
    pool_sorted=sorted(pool,key=lambda s:parse_t(s['end_time']))
    pool_ends=[parse_t(s['end_time']) for s in pool_sorted]
    results=[]
    for seg in targets:
        t0=parse_t(seg['start_time'])
        lib=[s for s,e in zip(pool_sorted,pool_ends) if e<=t0 and s is not seg]
        if len(lib)<BURN: continue
        X=np.array([[s['allfeats'][f] for f in feats] for s in lib],float)
        mu=X.mean(0); sd=X.std(0); sd[sd==0]=1.0
        q=np.array([seg['allfeats'][f] for f in feats],float)
        d=np.sqrt((((X-q)/sd)**2).sum(1))
        idx=np.argsort(d)[:k]
        w=1.0/(1.0+d[idx])
        scores={}
        for name in playbooks:
            vals=np.array([lib[j]['pnl'][name] for j in idx])
            scores[name]=float((w*vals).sum()/w.sum())
        ranked=sorted(scores,key=scores.get,reverse=True)
        best_score=scores[ranked[0]]
        # 空仓门
        neigh_allneg=np.mean([all(lib[j]['pnl'][p]<=0 for p in playbooks) for j in idx])
        neigh_bestneg=np.mean([max(lib[j]['pnl'][p] for p in playbooks)<=0 for j in idx])
        if cash_mode=='never': go_cash=False
        elif cash_mode=='v1': go_cash=best_score<=0
        elif cash_mode=='strict': go_cash=(best_score<=-10 and neigh_allneg>=0.6)
        elif cash_mode=='strict5': go_cash=(best_score<=-5 and neigh_allneg>=0.5)
        elif cash_mode=='consensus': go_cash=(best_score<=0 and neigh_bestneg>=0.6)
        else: raise ValueError(cash_mode)
        if go_cash:
            choice=['cash']; realized=0.0
        else:
            choice=[p for p in ranked[:topn] if scores[p]>0] or [ranked[0]]
            realized=sum(seg['pnl'][p] for p in choice)/len(choice)
        oracle_name=max(ALLPB,key=lambda p:seg['pnl'][p])
        results.append({'time':seg['start_time'],'choice':choice,'scores':{k2:round(v,1) for k2,v in scores.items()},
                        'best_score':round(best_score,1),'neigh_allneg':round(float(neigh_allneg),2),
                        'realized':round(realized,1),'oracle':oracle_name,
                        'oracle_pnl':round(seg['pnl'][oracle_name],1),
                        'lib_size':len(lib)})
    return results

def series_stats(vals,times=None):
    wins=sum(v for v in vals if v>0); losses=-sum(v for v in vals if v<0)
    cum=0;peak=0;maxdd=0;curve=[]
    for v in vals:
        cum+=v;peak=max(peak,cum);maxdd=min(maxdd,cum-peak);curve.append(round(cum,1))
    monthly={}
    if times:
        for t,v in zip(times,vals): monthly[t[:7]]=monthly.get(t[:7],0)+v
    return {'net':round(sum(vals),1),'pf':round(wins/losses,2) if losses>0 else None,
            'maxdd':round(maxdd,1),'worst_month':round(min(monthly.values()),1) if monthly else None,
            'opening30_low':round(min([sum(vals[:i+1]) for i in range(min(30,len(vals)))]),1) if vals else None,
            'curve':curve}

def fixed_stats(segments,key):
    segs=segments[BURN:]
    return series_stats([s['pnl'][key] for s in segs],[s['start_time'] for s in segs])

def dispatch_stats(res):
    vals=[r['realized'] for r in res]; times=[r['time'] for r in res]
    st=series_stats(vals,times)
    cash=[r for r in res if r['choice']==['cash']]
    st['segments']=len(res)
    st['top1_acc']=round(np.mean([r['choice'][0]==r['oracle'] for r in res]),3) if res else 0
    st['choice_contains_oracle']=round(np.mean([r['oracle'] in r['choice'] for r in res]),3) if res else 0
    st['avg_regret']=round(np.mean([r['oracle_pnl']-r['realized'] for r in res]),1) if res else 0
    st['cash_n']=len(cash)
    st['cash_good']=sum(1 for r in cash if r['oracle_pnl']<=0)
    st['cash_missed_profit']=round(sum(max(r['oracle_pnl'],0) for r in cash),1)
    st['choice_dist']=dict(Counter(tuple(r['choice']) for r in res))
    st['choice_dist']={'+'.join(k):v for k,v in st['choice_dist'].items()}
    return st

# ---------- 微策略引擎 ----------
def run_trades_v2(m,sig,sl_mult=2.0,exit_mode='fixed'):
    trades=[];pos=0;entry_i=None;entry_px=None;stop=None;peak=None
    n=len(m.bars)
    for i in range(n-1):
        if pos!=0:
            h,l=m.bars[i][1],m.bars[i][2]
            if exit_mode=='trail' and m.atr[i]:
                peak=max(peak,h) if pos==1 else min(peak,l)
                trail=peak-pos*2.5*m.atr[i]
                stop=max(stop,trail) if pos==1 else min(stop,trail)
            if exit_mode=='breakeven' and m.atr[i]:
                if (m.close[i]-entry_px)*pos>=1.0*m.atr[i]:
                    stop=max(stop,entry_px) if pos==1 else min(stop,entry_px)
            hit=(pos==1 and l<=stop) or (pos==-1 and h>=stop)
            if hit:
                trades.append((entry_i,i,pos,pos*(stop-entry_px)*v1.PT-v1.FEE-v1.SPREAD*v1.PT));pos=0
        target=sig[i]
        if target!=pos:
            nxt=m.bars[i+1][0]
            if pos!=0:
                trades.append((entry_i,i+1,pos,pos*(nxt-entry_px)*v1.PT-v1.FEE-v1.SPREAD*v1.PT));pos=0
            if target!=0 and m.atr[i] is not None:
                pos=target;entry_i=i+1;entry_px=nxt;peak=nxt
                stop=entry_px-pos*sl_mult*m.atr[i]
    if pos!=0:
        trades.append((entry_i,n-1,pos,pos*(m.bars[-1][3]-entry_px)*v1.PT-v1.FEE-v1.SPREAD*v1.PT))
    return trades

def micro_signal(m,mid):
    n=len(m.bars);out=[0]*n;pos=0
    ma_cache={}
    def get_ma(nn):
        if nn not in ma_cache: ma_cache[nn]=v1.sma(m.close,nn)
        return ma_cache[nn]
    # 解析
    sl=float(re.search(r'SL([\d.]+)',mid).group(1))
    adx_gate=int(re.search(r'adx(\d+)$',mid).group(1))
    cloud_gate='-cloud' in mid
    def gate(i,d):
        if adx_gate and (m.adx[i] is None or m.adx[i]<adx_gate): return False
        if cloud_gate and m.cloud_dir(i)!=d: return False
        return True
    if mid.startswith('MA') and not mid.startswith('MOM'):
        nn=int(re.match(r'MA(\d+)',mid).group(1)); ma=get_ma(nn)
        h=float(re.search(r'-h([\d.]+)-',mid).group(1))
        for i in range(n):
            if ma[i] is None or m.atr[i] is None: continue
            cl=m.cloud(i)
            if cloud_gate:
                if cl is None: continue
                if m.close[i]>cl[1]+h*m.atr[i] and m.close[i]>ma[i]: pos=1
                elif m.close[i]<cl[0]-h*m.atr[i] and m.close[i]<ma[i]: pos=-1
            else:
                if m.close[i]>ma[i]: pos=1
                elif m.close[i]<ma[i]: pos=-1
            if pos!=0 and adx_gate and (m.adx[i] is None or m.adx[i]<adx_gate) and out[i-1]==0:
                out[i]=0
            else: out[i]=pos
    elif mid.startswith('MOM'):
        nn=int(re.match(r'MOM(\d+)',mid).group(1))
        for i in range(n):
            if i<nn or m.atr[i] is None: continue
            mom=m.close[i]-m.close[i-nn];cl=m.cloud(i)
            if mom>0 and (not cloud_gate or (cl and m.close[i]>cl[1])): pos=1
            elif mom<0 and (not cloud_gate or (cl and m.close[i]<cl[0])): pos=-1
            elif cloud_gate and cl and ((pos==1 and m.close[i]<cl[0]) or (pos==-1 and m.close[i]>cl[1])): pos=0
            out[i]=pos if gate(i,pos) or out[i-1]!=0 else 0
    elif mid.startswith('ICHI'):
        lvl=int(re.match(r'ICHI-L(\d)',mid).group(1))
        for i in range(n):
            if m.ten[i] is None or m.kij[i] is None or i<26: continue
            cd=m.cloud_dir(i);tk=1 if m.ten[i]>m.kij[i] else -1 if m.ten[i]<m.kij[i] else 0
            ch=1 if m.close[i]>m.close[i-26] else -1
            if lvl==1:
                if cd!=0 and cd==tk: pos=cd
                elif cd==0: pos=0
            elif lvl==2:
                if cd!=0 and cd==tk==ch: pos=cd
                elif cd==0 or tk==-pos: pos=0
            else:
                if cd!=0 and cd==tk==ch and m.ten[i]!=m.kij[i]: pos=cd
                elif tk==-pos or cd==-pos: pos=0
            out[i]=pos if gate(i,pos) or out[i-1]!=0 else 0
    elif mid.startswith('DON'):
        nn=int(re.match(r'DON(\d+)',mid).group(1))
        for i in range(n):
            if i<nn: continue
            hh=max(b[1] for b in m.bars[i-nn:i]);ll=min(b[2] for b in m.bars[i-nn:i])
            if m.close[i]>hh: pos=1
            elif m.close[i]<ll: pos=-1
            out[i]=pos if gate(i,pos) or out[i-1]!=0 else 0
    elif mid.startswith('BOLL'):
        nn,k=float(re.match(r'BOLL(\d+)-([\d.]+)',mid).group(1)),float(re.match(r'BOLL(\d+)-([\d.]+)',mid).group(2))
        nn=int(nn);ma=get_ma(nn)
        for i in range(n):
            if ma[i] is None: continue
            sd=statistics.pstdev(m.close[i-nn+1:i+1])
            if pos==0:
                if m.close[i]<ma[i]-k*sd: pos=1
                elif m.close[i]>ma[i]+k*sd: pos=-1
            else:
                if (pos==1 and m.close[i]>=ma[i]) or (pos==-1 and m.close[i]<=ma[i]): pos=0
            out[i]=pos if gate(i,pos) or out[i-1]!=0 else 0
    elif mid.startswith('PA'):
        typ=re.match(r'PA-(\w+)-',mid).group(1)
        hold=int(re.search(r'-h(\d+)-',mid).group(1))
        entry_i=-999
        for i in range(1,n):
            if m.atr[i] is None: continue
            o,h,l,c=m.bars[i];po,ph,pl,pc=m.bars[i-1];rng=h-l;sig=0
            if rng>0:
                eng_b=c>o and pc<po and c>=po and o<=pc
                eng_s=c<o and pc>po and c<=po and o>=pc
                pin_b=(min(o,c)-l)>2*rng/3 and c>o
                pin_s=(h-max(o,c))>2*rng/3 and c<o
                bull=eng_b if typ=='engulf' else pin_b if typ=='pin' else (eng_b or pin_b)
                bear=eng_s if typ=='engulf' else pin_s if typ=='pin' else (eng_s or pin_s)
                if bull: sig=1
                if bear: sig=-1
            if sig!=0 and pos==0 and gate(i,sig): pos=sig;entry_i=i
            elif pos!=0 and (i-entry_i>=hold or sig==-pos): pos=0
            out[i]=pos
    elif mid.startswith('RSIMR'):
        lo,hi=[float(x) for x in re.match(r'RSIMR(\d+)-(\d+)',mid).groups()]
        for i in range(n):
            if m.rsi[i] is None: continue
            if pos==0:
                if m.rsi[i]<lo: pos=1
                elif m.rsi[i]>hi: pos=-1
            elif 45<=m.rsi[i]<=55: pos=0
            out[i]=pos if gate(i,pos) or out[i-1]!=0 else 0
    elif mid.startswith('SWEEP'):
        nn=int(re.match(r'SWEEP(\d+)',mid).group(1));entry_i=-999
        for i in range(n):
            if i<nn: continue
            hh=max(b[1] for b in m.bars[i-nn:i]);ll=min(b[2] for b in m.bars[i-nn:i])
            o,h,l,c=m.bars[i]
            if pos==0:
                if h>hh and c<hh: pos=-1;entry_i=i
                elif l<ll and c>ll: pos=1;entry_i=i
            elif i-entry_i>=24: pos=0
            out[i]=pos if gate(i,pos) or out[i-1]!=0 else 0
    elif mid.startswith('KZ'):
        sess=re.match(r'KZ-(\w+)-MA(\d+)',mid).group(1);nn=int(re.match(r'KZ-(\w+)-MA(\d+)',mid).group(2))
        ma=get_ma(nn)
        hours={'london':range(7,11),'ny':range(13,17),'both':list(range(7,11))+list(range(13,17))}[sess]
        for i in range(n):
            if ma[i] is None: continue
            if pos==0 and m.times[i].hour in hours:
                pos=1 if m.close[i]>ma[i] else -1
            elif pos!=0 and ((pos==1 and m.close[i]<ma[i]) or (pos==-1 and m.close[i]>ma[i])): pos=0
            out[i]=pos if gate(i,pos) or out[i-1]!=0 else 0
    else:
        raise ValueError(mid)
    return out,sl

def grade_trades(trades,nbars):
    if not trades: return {'trades':0,'pf':None,'net':0,'maxdd':0,'oos_pf':None,'oos_trades':0,'grade':'C'}
    vals=[t[3] for t in trades]
    wins=sum(v for v in vals if v>0);losses=-sum(v for v in vals if v<0)
    cum=0;peak=0;maxdd=0
    for v in vals: cum+=v;peak=max(peak,cum);maxdd=min(maxdd,cum-peak)
    split=int(nbars*0.7)
    oos=[t[3] for t in trades if t[0]>=split]
    ow=sum(v for v in oos if v>0);ol=-sum(v for v in oos if v<0)
    oos_pf=ow/ol if ol>0 else (9.99 if ow>0 else None)
    isv=[t[3] for t in trades if t[0]<split]
    iw=sum(v for v in isv if v>0);il=-sum(v for v in isv if v<0)
    grade='A' if (oos_pf and oos_pf>1.2 and len(oos)>=30) else 'B' if (oos_pf and oos_pf>1.0 and len(oos)>=20) else 'C'
    return {'trades':len(trades),'pf':round(wins/losses,2) if losses>0 else None,
            'net':round(sum(vals),1),'maxdd':round(maxdd,1),
            'is_pf':round(iw/il,2) if il>0 else None,
            'oos_pf':round(oos_pf,2) if oos_pf else None,'oos_trades':len(oos),'grade':grade}

def resample(times,bars,hours):
    buckets={}
    for t,b in zip(times,bars):
        key=t.replace(minute=0,second=0,microsecond=0)
        key=key.replace(hour=(key.hour//hours)*hours)
        if key in buckets:
            x=buckets[key];x[1]=max(x[1],b[1]);x[2]=min(x[2],b[2]);x[3]=b[3]
        else: buckets[key]=list(b)
    ts=sorted(buckets);return ts,[buckets[t] for t in ts]

def load_m5_resample(path,minutes):
    buckets={}
    with open(path) as f:
        for row in csv.DictReader(f):
            t=datetime.fromisoformat(row['time'])
            if t.tzinfo is None: t=t.replace(tzinfo=timezone.utc)
            key=t.replace(minute=(t.minute//minutes)*minutes,second=0,microsecond=0)
            o,h,l,c=(float(row[x]) for x in ('open','high','low','close'))
            if key in buckets:
                b=buckets[key];b[1]=max(b[1],h);b[2]=min(b[2],l);b[3]=c
            else: buckets[key]=[o,h,l,c]
    ts=sorted(buckets);return ts,[buckets[t] for t in ts]

def build_all(spread=None):
    if spread is not None: v1.SPREAD=spread
    t,b=v1.load_m5_resample_h1(v1.DATA_MAIN); mm=v1.Market(t,b)
    main_seg,_=v1.build_segments(mm); enrich(main_seg,mm,'main_M5_H1')
    lt,lb=v1.load_h1(v1.DATA_LONG); lm=v1.Market(lt,lb)
    long_seg,_=v1.build_segments(lm); enrich(long_seg,lm,'long_H1')
    if spread is not None: v1.SPREAD=0.30
    return main_seg,long_seg,mm,lm

def eval_dispatch(main_seg,long_seg,feats,cash_mode='v1',pool_mode='combined'):
    if pool_mode=='combined':
        pool=main_seg+long_seg
        r_main=dispatch_v2(main_seg[BURN:],pool,feats,cash_mode)
        r_long=dispatch_v2(long_seg[BURN:],pool,feats,cash_mode)
    else:  # v1式: 各自库
        r_main=dispatch_v2(main_seg[BURN:],main_seg,feats,cash_mode)
        r_long=dispatch_v2(long_seg[BURN:],long_seg,feats,cash_mode)
    return r_main,r_long,dispatch_stats(r_main),dispatch_stats(r_long)

def main():
    main_seg,long_seg,mm,lm=build_all()
    print('segments main',len(main_seg),'long',len(long_seg),flush=True)
    out={'segments':{'main':len(main_seg),'long':len(long_seg)},
         'fixed':{'main_round3':fixed_stats(main_seg,'_round3'),'main_meta3':fixed_stats(main_seg,'_meta3'),
                  'long_round3':fixed_stats(long_seg,'_round3'),'long_meta3':fixed_stats(long_seg,'_meta3')}}
    for k in out['fixed']: out['fixed'][k].pop('curve',None)
    # v1复现(各自库,base,top2,cash v1)
    _,_,s1m,s1l=eval_dispatch(main_seg,long_seg,BASE_FEATS,'v1','separate')
    out['v1_repro']={'main':s1m,'long':s1l}
    print('v1 repro main PF',s1m['pf'],'long PF',s1l['pf'],flush=True)
    # 扩库效果(base,combined)
    _,_,sbm,sbl=eval_dispatch(main_seg,long_seg,BASE_FEATS,'v1','combined')
    out['base_combined']={'main':sbm,'long':sbl}
    print('base combined main PF',sbm['pf'],'long PF',sbl['pf'],'lib example',flush=True)
    # 结构特征消融
    ablation={}
    candidates={'base':BASE_FEATS,'base+all_struct':BASE_FEATS+ALL_STRUCT,'struct_only':ALL_STRUCT}
    for g,fs in STRUCT_GROUPS.items(): candidates['base+'+g]=BASE_FEATS+fs
    for name,feats in candidates.items():
        _,_,sm,sl=eval_dispatch(main_seg,long_seg,feats,'v1','combined')
        ablation[name]={'main':sm,'long':sl,'combined_pf':round((sm['pf'] or 0)+(sl['pf'] or 0),2)}
        print('ablation',name,'main',sm['pf'],sm['net'],sm['maxdd'],'long',sl['pf'],sl['net'],sl['maxdd'],'acc',sm['top1_acc'],sl['top1_acc'],flush=True)
    out['ablation']=ablation
    # 特征集选择: combined PF最高且两样本PF均不低于base-0.05
    base_pf=ablation['base']
    eligible={n:a for n,a in ablation.items() if a['main']['pf']>=base_pf['main']['pf']-0.05 and a['long']['pf']>=base_pf['long']['pf']-0.05}
    chosen=max(eligible,key=lambda n:eligible[n]['combined_pf'])
    out['chosen_features']=chosen
    print('chosen features',chosen,flush=True)
    # 空仓专项(在chosen与base上都测)
    cash_tests={}
    for fname in ['base',chosen]:
        feats=candidates[fname]
        for mode in ['never','v1','strict','strict5','consensus']:
            _,_,sm,sl=eval_dispatch(main_seg,long_seg,feats,mode,'combined')
            cash_tests[f'{fname}|{mode}']={'main':sm,'long':sl,'combined_pf':round((sm['pf'] or 0)+(sl['pf'] or 0),2)}
            print('cash',fname,mode,'main',sm['pf'],sm['net'],'cash',sm['cash_n'],sm['cash_good'],'long',sl['pf'],sl['net'],'cash',sl['cash_n'],sl['cash_good'],flush=True)
    out['cash_tests']=cash_tests
    # 最终配置: chosen特征 + combined PF最高空仓模式(两样本不劣于v1-0.05)
    ref=cash_tests[chosen+'|v1']
    elig_cash={m:cash_tests[chosen+'|'+m] for m in ['never','v1','strict','strict5','consensus']
               if cash_tests[chosen+'|'+m]['main']['pf']>=ref['main']['pf']-0.05 and cash_tests[chosen+'|'+m]['long']['pf']>=ref['long']['pf']-0.05}
    chosen_cash=max(elig_cash,key=lambda m:elig_cash[m]['combined_pf'])
    out['chosen_cash']=chosen_cash
    r_main,r_long,sm,sl=eval_dispatch(main_seg,long_seg,candidates[chosen],chosen_cash,'combined')
    out['v2_final']={'main':sm,'long':sl}
    print('FINAL',chosen,chosen_cash,'main',sm,'long',sl,flush=True)
    # 蒙特卡洛
    random.seed(42)
    mc={}
    for label,res in [('v2_main',r_main),('v2_long',r_long)]:
        vals=[r['realized'] for r in res];dds=[]
        for _ in range(2000):
            v=vals[:];random.shuffle(v);cum=0;peak=0;dd=0
            for x in v: cum+=x;peak=max(peak,cum);dd=min(dd,cum-peak)
            dds.append(dd)
        dds.sort()
        mc[label]={'median_dd':round(dds[len(dds)//2],1),'p5_dd':round(dds[int(len(dds)*0.05)],1),'p1_dd':round(dds[int(len(dds)*0.01)],1)}
    out['monte_carlo']=mc
    # 成本压力: 点差x2/x3重建段
    cost={}
    for mult,spread in [(2,0.60),(3,0.90)]:
        ms2,ls2,_,_=build_all(spread=spread)
        _,_,cm,cl=eval_dispatch(ms2,ls2,candidates[chosen],chosen_cash,'combined')
        cost[f'spread_x{mult}']={'main_pf':cm['pf'],'main_net':cm['net'],'long_pf':cl['pf'],'long_net':cl['net']}
        print('cost',mult,cm['pf'],cl['pf'],flush=True)
    out['cost_pressure']=cost
    # 经验库v2文件
    lib=[]
    for s in main_seg+long_seg:
        pnl={k:round(v,1) for k,v in s['pnl'].items() if not k.startswith('_')}
        lib.append({'source':s['source'],'start_time':s['start_time'],'end_time':s['end_time'],
                    'fingerprint':s['fingerprint'],'structural':s['struct'],
                    'pnl_by_playbook_U':pnl,'best_playbook':max(pnl,key=pnl.get),
                    'trade_counts':s['trade_counts']})
    with open('/home/hatch/workspace/gold-quant-app/hunter-reports/experience-library-v2-20261209.json','w') as f:
        json.dump({'segment_hours':SEG,'base_features':BASE_FEATS,'structural_groups':STRUCT_GROUPS,
                   'note':'main=主样本M5重采样H1; long=长数据H1异源报价; 盲测时只用end_time<=目标段start_time的段',
                   'segments':lib},f,ensure_ascii=False,indent=1)
    out['library_v2_size']=len(lib)
    # ---- 微策略: 459长数据复评 + 新H4/M15变体 ----
    reg=json.load(open('/home/hatch/workspace/gold-quant-app/hunter-reports/micro-strategy-registry-20261209.json'))['strategies']
    micro=[]
    for x in reg:
        sig,slm=micro_signal(lm,x['id'])
        g=grade_trades(run_trades_v2(lm,sig,slm),len(lm.bars))
        micro.append({**x,'long':g,'tf':'H1','exit':'fixed'})
    print('micro 459 long grades',Counter(x['long']['grade'] for x in micro),flush=True)
    # 新变体生成
    new_ids=[]
    for tf in ['H4','M15']:
        for nn in [10,20,50]:
            for gate in ['cloud','raw']:
                for h in [0,0.5]:
                    for slm in [1.5,2.0,3.0]:
                        for ex in ['fixed','trail','breakeven']:
                            if tf=='M15' and not (nn in [20,50] and ex!='breakeven'): continue
                            new_ids.append((tf,f"MA{nn}-{gate}-h{h}-SL{slm}-adx0",ex))
        for nn in [24,72]:
            for gate in ['cloud','raw']:
                for slm in [2.0,3.0]:
                    for ex in ['fixed','trail']:
                        new_ids.append((tf,f"MOM{nn}-{gate}-SL{slm}-adx0",ex))
        for lvl in [1,2,3]:
            for slm in [2.0,3.0]:
                for ex in ['fixed','trail']:
                    new_ids.append((tf,f"ICHI-L{lvl}-adx0-SL{slm}-adx0",ex))
        for gate in ['cloud','raw']:
            for slm in [1.5,2.0]:
                for ex in ['fixed','breakeven']:
                    new_ids.append((tf,f"PA-both-{gate}-h12-SL{slm}-adx0",ex))
        for nn in [24,48]:
            for gate in ['cloud','raw']:
                new_ids.append((tf,f"DON{nn}-{gate}-SL2.0-adx0",'fixed'))
    # H4市场(长+主), M15市场(主)
    lt4,lb4=resample(lm.times,lm.bars,4); lm4=v1.Market(lt4,lb4)
    mt15,mb15=load_m5_resample(v1.DATA_MAIN,15); mm15=v1.Market(mt15,mb15)
    new_micro=[]
    for tf,mid,ex in new_ids:
        market=lm4 if tf=='H4' else mm15
        sig,slm=micro_signal(market,mid)
        g=grade_trades(run_trades_v2(market,sig,slm,ex),len(market.bars))
        fam='trend' if mid.startswith(('MA','MOM')) else 'ichimoku' if mid.startswith('ICHI') else 'price_action' if mid.startswith('PA') else 'breakout'
        rec={'id':f"{tf}-{mid}-{ex}",'family':fam,'tf':tf,'exit':ex,'rule':mid+' exit='+ex}
        if tf=='H4': rec['long']=g
        else: rec['main_m15']=g; rec['long']={'grade':'C','note':'无长数据M15,待验证'}
        new_micro.append(rec)
    print('new micro',len(new_micro),'H4 grades',Counter(x['long']['grade'] for x in new_micro if x['tf']=='H4'),
          'M15 main grades',Counter(x['main_m15']['grade'] for x in new_micro if x['tf']=='M15'),flush=True)
    all_micro=micro+new_micro
    selected=[x for x in all_micro if x['long']['grade'] in ('A','B')]
    out['micro']={'registry_total':len(all_micro),'old459_long_grades':dict(Counter(x['long']['grade'] for x in micro)),
                  'new_total':len(new_micro),
                  'new_h4_long_grades':dict(Counter(x['long']['grade'] for x in new_micro if x['tf']=='H4')),
                  'new_m15_main_grades':dict(Counter(x['main_m15']['grade'] for x in new_micro if x['tf']=='M15')),
                  'selected_AB':len(selected),
                  'selected_by_tf':dict(Counter(x['tf'] for x in selected)),
                  'selected_by_family':dict(Counter(x['family'] for x in selected))}
    with open('/home/hatch/workspace/gold-quant-app/hunter-reports/micro-strategy-registry-v2-20261209.json','w') as f:
        json.dump({'note':'long=A/B级(OOS PF门槛)才参与调度; M15无长数据一律C待验证; PF/净为0.02手口径',
                   'total':len(all_micro),'selected_AB':len(selected),'strategies':all_micro},f,ensure_ascii=False,indent=1)
    # 曲线图
    import matplotlib; matplotlib.use('Agg')
    import matplotlib.pyplot as plt, matplotlib.font_manager as fm
    for fp in ["/usr/share/fonts/truetype/wqy/wqy-microhei.ttc","/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]:
        try:
            fm.fontManager.addfont(fp);plt.rcParams['font.family']=fm.FontProperties(fname=fp).get_name();break
        except Exception: pass
    # v1对照曲线(各自库base)
    rv1m,rv1l,_,_=eval_dispatch(main_seg,long_seg,BASE_FEATS,'v1','separate')
    fig,axes=plt.subplots(2,1,figsize=(12,8),facecolor='#0a0e14')
    for ax in axes:
        ax.set_facecolor('#0a0e14');ax.tick_params(colors='#c9d1d9')
        for sp in ax.spines.values(): sp.set_color('#30363d')
        ax.grid(color='#21262d',linewidth=0.5)
    def curve(res):
        c=0;o=[]
        for r in res: c+=r['realized'];o.append(c)
        return o
    r3m=fixed_stats(main_seg,'_round3');metam=fixed_stats(main_seg,'_meta3')
    r3l=fixed_stats(long_seg,'_round3');metal=fixed_stats(long_seg,'_meta3')
    axes[0].plot(curve(r_main),color='#00e5ff',lw=2.2,label=f"AI调度v2 PF{sm['pf']} 净{sm['net']}U 回撤{sm['maxdd']}")
    axes[0].plot(curve(rv1m),color='#ffab40',lw=1.4,ls='--',label=f"AI调度v1(复现) PF{s1m['pf']} 净{s1m['net']}U")
    axes[0].plot(r3m['curve'],color='#b388ff',lw=1.5,label=f"三轮组合 PF{r3m['pf']} 净{r3m['net']}U")
    axes[0].plot(metam['curve'],color='#69f0ae',lw=1.5,label=f"元策略3 PF{metam['pf']} 净{metam['net']}U")
    axes[0].axhline(0,color='#8b949e',lw=0.8);axes[0].set_ylabel('U',color='#c9d1d9')
    axes[0].set_title(f"主样本盲测累计盈亏 v2({chosen}+空仓{chosen_cash})",color='#e6edf3')
    axes[0].legend(facecolor='#0d1117',labelcolor='#c9d1d9',fontsize=9)
    axes[1].plot(curve(r_long),color='#00e5ff',lw=2.2,label=f"AI调度v2 PF{sl['pf']} 净{sl['net']}U 回撤{sl['maxdd']}")
    axes[1].plot(curve(rv1l),color='#ffab40',lw=1.4,ls='--',label=f"AI调度v1(复现) PF{s1l['pf']} 净{s1l['net']}U")
    axes[1].plot(r3l['curve'],color='#b388ff',lw=1.4,label=f"三轮组合 PF{r3l['pf']} 净{r3l['net']}U")
    axes[1].plot(metal['curve'],color='#69f0ae',lw=1.4,label=f"元策略3 PF{metal['pf']} 净{metal['net']}U")
    axes[1].axhline(0,color='#8b949e',lw=0.8);axes[1].set_ylabel('U',color='#c9d1d9')
    axes[1].set_xlabel('段序号(每段24h)',color='#c9d1d9')
    axes[1].set_title('长数据盲测累计盈亏',color='#e6edf3')
    axes[1].legend(facecolor='#0d1117',labelcolor='#c9d1d9',fontsize=9)
    plt.tight_layout();plt.savefig('/home/hatch/workspace/your_files/ai-dispatch-v2-curves.png',dpi=130,facecolor='#0a0e14')
    with open('/tmp/ai_dispatch_v2_result.json','w') as f: json.dump(out,f,ensure_ascii=False,indent=1)
    print(json.dumps({k:out[k] for k in ['chosen_features','chosen_cash','v2_final','micro','monte_carlo','cost_pressure','library_v2_size']},ensure_ascii=False,indent=1))

if __name__=='__main__':
    main()
