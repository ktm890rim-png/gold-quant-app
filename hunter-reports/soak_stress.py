#!/usr/bin/env python3
"""AI调度 v2最终版+Always In 压力浸泡测试。
配置: 基础指纹+摆动+关键位+AlwaysIn(EMA20位置+5根斜率同向, Brooks消融复现 PF2.91/1.50),
共识空仓门, Top2集成, 合并经验库滚动盲测。金额各0.01手等效(引擎值减半, 与v2报告口径一致)。
"""
import importlib.util, json, random
from datetime import timezone
import numpy as np
spec=importlib.util.spec_from_file_location("v2","/home/hatch/workspace/gold-quant-app/hunter-reports/ai_dispatch_v2.py")
v2=importlib.util.module_from_spec(spec); spec.loader.exec_module(v2)
v1=v2.v1
BURN=v2.BURN; VERIFIED=v2.VERIFIED; ALLPB=v2.ALLPB

def ema(x,n):
    out=[None]*len(x); k=2/(n+1); e=None
    for i,v in enumerate(x):
        e=v if e is None else v*k+e*(1-k)
        if i>=n-1: out[i]=e
    return out

def add_always_in(segs,m):
    e20=ema(m.close,20)
    for s in segs:
        i=s['start_bar']-1; a=m.atr[i] or 1.0; c=m.close[i]
        if e20[i] is None or i<5 or e20[i-5] is None:
            s['allfeats']['always_in']=0.0; continue
        dist=c-e20[i]; slope=e20[i]-e20[i-5]
        s['allfeats']['always_in']=1.0 if dist>0 and slope>0 else -1.0 if dist<0 and slope<0 else 0.0
    return segs

GROUPS={'base':v2.BASE_FEATS,'swings':v2.STRUCT_GROUPS['swings'],
        'keylevels':v2.STRUCT_GROUPS['keylevels'],'always_in':['always_in']}
FEATS=[f for g in GROUPS.values() for f in g]

def dispatch_custom(targets,pool,feats=FEATS,weights=None,k=10,cash_frac=0.6,score_thresh=0.0,topn=2):
    wvec=np.array([(weights or {}).get(g,1.0) for g,fs in GROUPS.items() for f in fs],float) \
        if feats==FEATS else np.ones(len(feats))
    pool_sorted=sorted(pool,key=lambda s:v2.parse_t(s['end_time']))
    pool_ends=[v2.parse_t(s['end_time']) for s in pool_sorted]
    results=[]
    for seg in targets:
        t0=v2.parse_t(seg['start_time'])
        lib=[s for s,e in zip(pool_sorted,pool_ends) if e<=t0 and s is not seg]
        if len(lib)<BURN: continue
        X=np.array([[s['allfeats'][f] for f in feats] for s in lib],float)
        mu=X.mean(0); sd=X.std(0); sd[sd==0]=1.0
        q=np.array([seg['allfeats'][f] for f in feats],float)
        d=np.sqrt((wvec*(((X-q)/sd)**2)).sum(1))
        idx=np.argsort(d)[:k]
        w=1.0/(1.0+d[idx])
        scores={name:float((w*np.array([lib[j]['pnl'][name] for j in idx])).sum()/w.sum())
                for name in VERIFIED}
        ranked=sorted(scores,key=scores.get,reverse=True)
        best=scores[ranked[0]]
        neigh_bestneg=float(np.mean([max(lib[j]['pnl'][p] for p in VERIFIED)<=0 for j in idx]))
        go_cash=(best<=score_thresh and neigh_bestneg>=cash_frac)
        if go_cash:
            choice=['cash']; realized=0.0
        else:
            choice=[p for p in ranked[:topn] if scores[p]>0] or [ranked[0]]
            realized=sum(seg['pnl'][p] for p in choice)/len(choice)
        oracle=max(ALLPB,key=lambda p:seg['pnl'][p])
        results.append({'time':seg['start_time'],'seg':seg,'choice':choice,
                        'realized':realized/2,'oracle':oracle,'oracle_pnl':seg['pnl'][oracle]/2})
    return results

def stats(vals,times=None):
    st=v2.series_stats(vals,times); st.pop('curve',None); return st

def run_both(main_seg,long_seg,**kw):
    pool=main_seg+long_seg
    rm=dispatch_custom(main_seg[BURN:],pool,**kw)
    rl=dispatch_custom(long_seg[BURN:],pool,**kw)
    return rm,rl,stats([r['realized'] for r in rm],[r['time'] for r in rm]), \
               stats([r['realized'] for r in rl],[r['time'] for r in rl])

def module_trades(m):
    mt={'ma50':v1.run_trades(m,v1.sig_ma50(m)),'ts72':v1.run_trades(m,v1.sig_ts72(m))}
    for name,fn in v1.PLAYBOOKS.items():
        if fn: mt[name]=v1.run_trades(m,fn(m))
    return mt

def dispatched_trades(res,mt,m):
    """重构调度实际交易序列(0.01手等效权重), 含入场ATR供滑点压力用"""
    out=[]
    for r in res:
        seg=r['seg']; s,e=seg['start_bar'],seg['end_bar']
        if r['choice']==['cash']: continue
        for pb in r['choice']:
            parts=[('ma50',0.5),('ts72',0.5)] if pb=='trend' else [(pb,1.0)]
            for mod,frac in parts:
                w=frac/len(r['choice'])/2  # /2: 0.02手->0.01手等效
                for (ei,xi,d,p) in mt[mod]:
                    if s<=ei<e:
                        out.append({'seg_time':r['time'],'mod':mod,'entry_bar':ei,'dir':d,
                                    'pnl':p*w,'atr':m.atr[ei-1] if ei>0 and m.atr[ei-1] else (m.atr[ei] or 0),
                                    'weight':w})
    return out

def mc_dd(vals,n=1000,seed=42):
    rng=random.Random(seed); dds=[]; nets=[]
    for _ in range(n):
        v=vals[:]; rng.shuffle(v); cum=peak=dd=0.0
        for x in v:
            cum+=x; peak=max(peak,cum); dd=min(dd,cum-peak)
        dds.append(dd); nets.append(cum)
    dds.sort()
    q=lambda p:round(dds[min(n-1,int(n*p))],1)
    return {'n':n,'dd_median':q(0.5),'dd_p90_worst':q(0.10),'dd_p95_worst':q(0.05),
            'dd_p99_worst':q(0.01),'dd_worst':round(dds[0],1),
            'prob_dd_below_-250':round(np.mean([d<-250 for d in dds]),3),
            'prob_dd_below_-500':round(np.mean([d<-500 for d in dds]),3),
            'prob_dd_below_-1000':round(np.mean([d<-1000 for d in dds]),3)}

def main():
    main_seg,long_seg,mm,lm=v2.build_all()
    add_always_in(main_seg,mm); add_always_in(long_seg,lm)
    out={}
    rm,rl,sm,sl=run_both(main_seg,long_seg)
    out['baseline']={'main':sm,'long':sl,'main_segs':len(rm),'long_segs':len(rl)}
    print('BASELINE main',sm,'long',sl,flush=True)
    # 固定组合对照(同段, 减半口径)
    for label,segs in [('main',main_seg),('long',long_seg)]:
        for key in ['_round3','_meta3']:
            st=stats([s['pnl'][key]/2 for s in segs[BURN:]],[s['start_time'] for s in segs[BURN:]])
            out['baseline'][f'{label}{key}']=st
    print('FIXED', {k:out['baseline'][k] for k in out['baseline'] if '_' in k},flush=True)

    # ---- ① 蒙特卡洛: 交易级 + 段级 ----
    mt_m=module_trades(mm); mt_l=module_trades(lm)
    tr_m=dispatched_trades(rm,mt_m,mm); tr_l=dispatched_trades(rl,mt_l,lm)
    out['trade_recon']={'main_trades':len(tr_m),'main_trade_net':round(sum(t['pnl'] for t in tr_m),1),
                        'main_seg_net':sm['net'],'long_trades':len(tr_l),
                        'long_trade_net':round(sum(t['pnl'] for t in tr_l),1),'long_seg_net':sl['net']}
    print('RECON',out['trade_recon'],flush=True)
    out['monte_carlo']={
        'main_trade_level':mc_dd([t['pnl'] for t in tr_m]),
        'long_trade_level':mc_dd([t['pnl'] for t in tr_l]),
        'main_segment_level':mc_dd([r['realized'] for r in rm]),
        'long_segment_level':mc_dd([r['realized'] for r in rl]),
    }
    print('MC',json.dumps(out['monte_carlo'],ensure_ascii=False),flush=True)

    # ---- ② 成本压力: 点差倍数(重建段重跑调度) ----
    cost={}
    for mult in [2,3,5]:
        ms2,ls2,mm2,lm2=v2.build_all(spread=0.30*mult)
        add_always_in(ms2,mm2); add_always_in(ls2,lm2)
        _,_,cm,cl=run_both(ms2,ls2)
        cost[f'spread_x{mult}']={'main':cm,'long':cl}
        print('SPREAD x',mult,cm,cl,flush=True)
    # 滑点: 每笔往返额外 k*ATR_entry 价格单位, 段级扣减
    slip={}
    for k in [0.1,0.25,0.5,1.0]:
        entry={}
        for label,res,trades in [('main',rm,tr_m),('long',rl,tr_l)]:
            seg_cost={}
            for t in trades:
                seg_cost[t['seg_time']]=seg_cost.get(t['seg_time'],0)+k*t['atr']*v1.PT*t['weight']
            vals=[r['realized']-seg_cost.get(r['time'],0) for r in res]
            entry[label]=stats(vals,[r['time'] for r in res])
            entry[label]['total_slip_cost']=round(sum(seg_cost.values()),1)
        slip[f'slip_{k}ATR']=entry
        print('SLIP',k,entry,flush=True)
    out['cost_pressure']={'spread':cost,'slippage':slip}

    # ---- ③ 极端段浸泡 ----
    def seg_metrics(seg,m):
        s,e=seg['start_bar'],seg['end_bar']
        gaps=[]
        for i in range(s,e):
            if i>0 and m.atr[i-1]:
                gaps.append(abs(m.bars[i][0]-m.bars[i-1][3])/m.atr[i-1])
        a=m.atr[s-1] or 1.0
        prior_ret=(m.close[s-1]-m.close[s-73])/a if s>=73 else 0
        seg_ret=(m.close[e-1]-m.close[s-1])/a
        hh=max(b[1] for b in m.bars[s:e]); ll=min(b[2] for b in m.bars[s:e])
        return {'max_gap_atr':max(gaps) if gaps else 0,'atr_pct':seg['fingerprint']['atr_pct'],
                'adx':seg['fingerprint']['adx'],'prior72_ret_atr':prior_ret,'seg_ret_atr':seg_ret,
                'reversal_score':-prior_ret*seg_ret,'range_width_atr':(hh-ll)/a}
    extreme={}
    for label,res,m in [('main',rm,mm),('long',rl,lm)]:
        rows=[]
        for r in res:
            met=seg_metrics(r['seg'],m)
            rows.append({**met,'time':r['time'],'choice':'+'.join(r['choice']),
                         'dispatch':round(r['realized'],1),
                         'round3':round(r['seg']['pnl']['_round3']/2,1),
                         'meta3':round(r['seg']['pnl']['_meta3']/2,1)})
        cats={
          'highvol_gap':sorted(rows,key=lambda x:(x['atr_pct']+min(x['max_gap_atr'],3)/3),reverse=True)[:10],
          'trend_reversal':sorted(rows,key=lambda x:x['reversal_score'],reverse=True)[:10],
          'long_range':sorted([x for x in rows if x['adx']<25],key=lambda x:x['adx'])[:10],
          'worst_dispatch':sorted(rows,key=lambda x:x['dispatch'])[:10],
        }
        extreme[label]={}
        for cname,sel in cats.items():
            extreme[label][cname]={
                'n':len(sel),
                'dispatch_sum':round(sum(x['dispatch'] for x in sel),1),
                'round3_sum':round(sum(x['round3'] for x in sel),1),
                'meta3_sum':round(sum(x['meta3'] for x in sel),1),
                'dispatch_worst':min(x['dispatch'] for x in sel) if sel else None,
                'cash_n':sum(1 for x in sel if x['choice']=='cash'),
                'rows':[{k:(round(v,2) if isinstance(v,float) else v) for k,v in x.items()} for x in sel],
            }
            print('EXTREME',label,cname,extreme[label][cname]['dispatch_sum'],
                  extreme[label][cname]['round3_sum'],extreme[label][cname]['meta3_sum'],flush=True)
    out['extreme_segments']=extreme

    # ---- ④ 参数扰动 ----
    pert={}
    def add_pert(name,**kw):
        _,_,pm,pl=run_both(main_seg,long_seg,**kw)
        pert[name]={'main':pm,'long':pl}
        print('PERT',name,'main PF',pm['pf'],'net',pm['net'],'dd',pm['maxdd'],
              '| long PF',pl['pf'],'net',pl['net'],'dd',pl['maxdd'],flush=True)
    for g in GROUPS:
        for f in [0.8,1.2]:
            add_pert(f'weight_{g}_x{f}',weights={g:f})
    add_pert('K8',k=8); add_pert('K12',k=12); add_pert('K5',k=5); add_pert('K20',k=20)
    add_pert('cash_frac_0.48',cash_frac=0.48); add_pert('cash_frac_0.72',cash_frac=0.72)
    add_pert('score_thresh_-2',score_thresh=-2); add_pert('score_thresh_+2',score_thresh=2)
    add_pert('top1',topn=1); add_pert('top3',topn=3)
    out['perturbation']=pert

    with open('/tmp/soak_stress_result.json','w') as f:
        json.dump(out,f,ensure_ascii=False,indent=1)
    print('DONE')

if __name__=='__main__':
    main()
