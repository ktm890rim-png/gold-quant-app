#!/usr/bin/env python3
"""调度粒度浸泡测试: 段长/Top-K/专家权重/微策略池规模 四组对照。
基准: v2最终配置(基础指纹+摆动+关键位, 空仓共识门, Top2, 合并经验库) + Always In指纹(阿布)。
盲测铁律: 经验库只含 end_time<=目标段start_time 的段; 专家权重只用已结束段结果更新。
金额各0.01手等效(原始0.02手减半), PF不变。IS/OOS=目标段按时间前70%/后30%分段报告。
"""
import json, math, bisect, re
from datetime import timedelta
import importlib.util
spec=importlib.util.spec_from_file_location("v2","/home/hatch/workspace/gold-quant-app/hunter-reports/ai_dispatch_v2.py")
v2=importlib.util.module_from_spec(spec); spec.loader.exec_module(v2)
v1=v2.v1
import numpy as np

FEATS=v2.BASE_FEATS+v2.STRUCT_GROUPS['swings']+v2.STRUCT_GROUPS['keylevels']+['always_in']
FEATS_NOAI=v2.BASE_FEATS+v2.STRUCT_GROUPS['swings']+v2.STRUCT_GROUPS['keylevels']
VERIFIED=v2.VERIFIED
ALL6=["trend","ichimoku","price_action","mean_reversion","breakout","smc"]

def ema(x,n):
    out=[None]*len(x); k=2/(n+1); e=None
    for i,v in enumerate(x):
        e=v if e is None else v*k+e*(1-k)
        if i>=n-1: out[i]=e
    return out

def slim_struct(m,i,ema20):
    """只算摆动+关键位+AlwaysIn(与v2 structural_feats对应字段同公式)"""
    c=m.close[i]; a=m.atr[i] or 1.0
    sw=v2.swings(m,i)
    highs=[s for s in sw if s[2]=='H']; lows=[s for s in sw if s[2]=='L']
    f={}
    trend_score=0
    for seq in (highs,lows):
        for k in range(1,len(seq)):
            trend_score+= 1 if seq[k][1]>seq[k-1][1] else -1 if seq[k][1]<seq[k-1][1] else 0
    f['sw_trend']=v2.cap(trend_score/4.0,-3,3)
    f['sw_high_dist']=v2.cap((highs[-1][1]-c)/a) if highs else 0.0
    f['sw_low_dist']=v2.cap((c-lows[-1][1])/a) if lows else 0.0
    f['sw_high_age']=min((i-highs[-1][0])/48.0,3) if highs else 3.0
    f['sw_low_age']=min((i-lows[-1][0])/48.0,3) if lows else 3.0
    f['sw_hh']=1 if len(highs)>=2 and highs[-1][1]>highs[-2][1] else -1 if len(highs)>=2 else 0
    f['sw_hl']=1 if len(lows)>=2 and lows[-1][1]>lows[-2][1] else -1 if len(lows)>=2 else 0
    if i>=48:
        f['dist_48h_high']=v2.cap((max(b[1] for b in m.bars[i-48:i])-c)/a)
        f['dist_48h_low']=v2.cap((c-min(b[2] for b in m.bars[i-48:i]))/a)
        f['dist_prevday_high']=v2.cap((max(b[1] for b in m.bars[i-48:i-24])-c)/a)
        f['dist_prevday_low']=v2.cap((c-min(b[2] for b in m.bars[i-48:i-24]))/a)
    else:
        f['dist_48h_high']=f['dist_48h_low']=f['dist_prevday_high']=f['dist_prevday_low']=0
    # Always In(阿布): 价格相对EMA20位置 + EMA20斜率(10根)同向
    if ema20[i] is not None and i>=10 and ema20[i-10] is not None:
        slope=ema20[i]-ema20[i-10]
        f['always_in']=1 if (c>ema20[i] and slope>0) else -1 if (c<ema20[i] and slope<0) else 0
    else:
        f['always_in']=0
    return {k:round(float(v),3) for k,v in f.items()}

def build_segments_len(m,seg_len,module_trades):
    n=len(m.bars); ema20=ema(m.close,20)
    ma_trades=module_trades['ma50']; ts_trades=module_trades['ts72']
    segments=[]
    for s in range(120,n-seg_len,seg_len):
        e=s+seg_len
        def seg_pnl(trades): return sum(p for (ei,xi,d,p) in trades if s<=ei<e)
        pnl={}
        pnl['trend']=0.5*seg_pnl(ma_trades)+0.5*seg_pnl(ts_trades)
        for name in v1.PLAYBOOKS:
            if name!='trend': pnl[name]=seg_pnl(module_trades[name])
        pnl['cash']=0.0
        counts={name:sum(1 for (ei,xi,d,p) in module_trades.get(name,[]) if s<=ei<e) for name in module_trades}
        st=slim_struct(m,s-1,ema20)
        fp=v1.fingerprint(m,s-1)
        segments.append({'start_bar':s,'end_bar':e,'start_time':m.times[s].isoformat(),
                         'end_time':(m.times[e-1]+timedelta(hours=1)).isoformat(),
                         'fingerprint':fp,'struct':st,'allfeats':{**fp,**st},
                         'pnl':pnl,'trade_counts':counts})
    return segments

def module_trades_of(m):
    mt={'ma50':v1.run_trades(m,v1.sig_ma50(m)),'ts72':v1.run_trades(m,v1.sig_ts72(m))}
    for name,fn in v1.PLAYBOOKS.items():
        if fn: mt[name]=v1.run_trades(m,fn(m))
    return mt

def stats(vals,times):
    vals=[v/2 for v in vals]  # 0.01手等效
    st=v2.series_stats(vals,times)
    n=len(vals); cut=int(n*0.7)
    def pf(vs):
        w=sum(v for v in vs if v>0); l=-sum(v for v in vs if v<0)
        return round(w/l,2) if l>0 else None
    st['segments']=n; st['is_pf']=pf(vals[:cut]); st['oos_pf']=pf(vals[cut:])
    st['is_net']=round(sum(vals[:cut]),1); st['oos_net']=round(sum(vals[cut:]),1)
    st.pop('curve',None)
    return st

def dispatch_gen(targets,pool,feats,playbooks,mode='topk',topn=2,eta=0.3,prior='equal',k=10):
    """mode: topk硬选 / expert专家权重(全信息在线更新, 只用已结束段)。
    空仓共识门与v2一致(基于指纹近邻分数)。"""
    pool_sorted=sorted(pool,key=lambda s:v2.parse_t(s['end_time']))
    pool_ends=[v2.parse_t(s['end_time']) for s in pool_sorted]
    # 预提取池特征矩阵与pnl矩阵
    Xall=np.array([[s['allfeats'][f] for f in feats] for s in pool_sorted],float)
    Pall=np.array([[s['pnl'][p] for p in playbooks] for s in pool_sorted],float)
    weights=np.ones(len(playbooks))/len(playbooks)
    results=[]; prev_choice=None; prev_w=None
    for seg in targets:
        t0=v2.parse_t(seg['start_time'])
        lib_n=bisect.bisect_right(pool_ends,t0)
        # 排除自身(同源同段): 若自身在池中且end<=start不可能(end>start), 无需排除
        if lib_n<30: continue
        X=Xall[:lib_n]; P=Pall[:lib_n]
        mu=X.mean(0); sd=X.std(0); sd[sd==0]=1.0
        q=np.array([seg['allfeats'][f] for f in feats],float)
        d=np.sqrt((((X-q)/sd)**2).sum(1))
        idx=np.argsort(d)[:k]
        w=1.0/(1.0+d[idx])
        scores=(w[:,None]*P[idx]).sum(0)/w.sum()
        ranked=list(np.argsort(-scores))
        best_score=float(scores[ranked[0]])
        neigh_bestneg=float(np.mean([max(P[j])<=0 for j in idx]))
        go_cash=(best_score<=0 and neigh_bestneg>=0.6)
        seg_pnl=np.array([seg['pnl'][p] for p in playbooks],float)
        if go_cash:
            choice=['cash']; realized=0.0; alloc=np.zeros(len(playbooks))
        elif mode=='topk':
            chosen=[j for j in ranked[:topn] if scores[j]>0] or [ranked[0]]
            alloc=np.zeros(len(playbooks))
            for j in chosen: alloc[j]=1.0/len(chosen)
            choice=[playbooks[j] for j in chosen]
            realized=float(alloc@seg_pnl)
        elif mode=='expert':
            if prior=='fingerprint':
                # 指纹分数softmax作先验, 与专家权重相乘再归一
                sc=np.array(scores)/50.0; sc=sc-sc.max()
                alloc=weights*np.exp(sc); alloc=alloc/alloc.sum()
            else:
                alloc=weights.copy()
            choice=[playbooks[j] for j in np.argsort(-alloc)[:2]]
            realized=float(alloc@seg_pnl)
        else: raise ValueError(mode)
        # 换手: 配置权重L1变化/2
        turnover=float(np.abs(alloc-prev_w).sum()/2) if prev_w is not None else 0.0
        switched=1 if (prev_choice is not None and set(choice)!=set(prev_choice)) else 0
        oracle_j=int(np.argmax(seg_pnl))
        results.append({'time':seg['start_time'],'choice':choice,'realized':realized,
                        'oracle':playbooks[oracle_j] if seg_pnl[oracle_j]>0 else 'cash',
                        'oracle_pnl':max(float(seg_pnl[oracle_j]),0.0),
                        'turnover':turnover,'switched':switched,'cash':go_cash,
                        'alloc':{playbooks[j]:round(float(alloc[j]),3) for j in range(len(playbooks)) if alloc[j]>0.001}})
        prev_choice=choice; prev_w=alloc
        # 专家权重更新: 段结束后全信息(各打法本段pnl已知), 奖励缩放/50截断
        if mode=='expert':
            r=np.clip(seg_pnl/2/50.0,-2,2)
            weights=weights*np.exp(eta*r); weights=weights/weights.sum()
    return results

def summarize(res):
    vals=[r['realized'] for r in res]; times=[r['time'] for r in res]
    st=stats(vals,times)
    st['top1_acc']=round(float(np.mean([r['choice'][0]==r['oracle'] for r in res])),3) if res else 0
    st['cash_n']=sum(1 for r in res if r['cash'])
    st['avg_turnover']=round(float(np.mean([r['turnover'] for r in res])),3) if res else 0
    st['switch_rate']=round(float(np.mean([r['switched'] for r in res])),3) if res else 0
    return st

def run_cfg(main_seg,long_seg,burn_n,**kw):
    pool=main_seg+long_seg
    rm=dispatch_gen(main_seg[burn_n:],pool,**kw)
    rl=dispatch_gen(long_seg[burn_n:],pool,**kw)
    return summarize(rm),summarize(rl)

def main():
    t,b=v1.load_m5_resample_h1(v1.DATA_MAIN); mm=v1.Market(t,b)
    lt,lb=v1.load_h1(v1.DATA_LONG); lm=v1.Market(lt,lb)
    print('bars main',len(mm.bars),'long',len(lm.bars),flush=True)
    mt_main=module_trades_of(mm); mt_long=module_trades_of(lm)
    out={}

    # ---- 基准复现: 24h, v2特征(无AI) Top2 / +AlwaysIn Top2 ----
    seg24_main=build_segments_len(mm,24,mt_main); seg24_long=build_segments_len(lm,24,mt_long)
    print('seg24',len(seg24_main),len(seg24_long),flush=True)
    for label,feats in [('v2_noAI',FEATS_NOAI),('v2_plusAI',FEATS)]:
        sm,sl=run_cfg(seg24_main,seg24_long,30,feats=feats,playbooks=VERIFIED,mode='topk',topn=2)
        out['baseline_'+label]={'main':sm,'long':sl}
        print('baseline',label,'main',sm,'long',sl,flush=True)

    # ---- ① 段长浸泡 ----
    out['seg_len']={}
    segs_by_len={24:(seg24_main,seg24_long)}
    for seg_len in [12,24,48,72]:
        if seg_len==24:
            ms,ls=seg24_main,seg24_long
        else:
            ms=build_segments_len(mm,seg_len,mt_main); ls=build_segments_len(lm,seg_len,mt_long)
            segs_by_len[seg_len]=(ms,ls)
        burn_n=max(10,round(720/seg_len))  # 种子期恒定720h
        sm,sl=run_cfg(ms,ls,burn_n,feats=FEATS,playbooks=VERIFIED,mode='topk',topn=2)
        out['seg_len'][str(seg_len)]={'burn_n':burn_n,'main_segs':len(ms),'long_segs':len(ls),'main':sm,'long':sl}
        print('seg_len',seg_len,'burn',burn_n,'main',sm,'long',sl,flush=True)

    # ---- ② Top-K (24h) ----
    out['topk']={}
    for label,pbs in [('verified3',VERIFIED),('all6',ALL6)]:
        for K in [1,2,3,5]:
            if K>len(pbs): continue
            sm,sl=run_cfg(seg24_main,seg24_long,30,feats=FEATS,playbooks=pbs,mode='topk',topn=K)
            out['topk'][f'{label}_K{K}']={'main':sm,'long':sl}
            print('topk',label,K,'main',sm,'long',sl,flush=True)

    # ---- ③ 专家权重 vs 硬Top2 (24h) ----
    out['expert']={}
    for prior in ['equal','fingerprint']:
        for eta in [0.1,0.3,1.0]:
            sm,sl=run_cfg(seg24_main,seg24_long,30,feats=FEATS,playbooks=VERIFIED,mode='expert',eta=eta,prior=prior)
            out['expert'][f'{prior}_eta{eta}']={'main':sm,'long':sl}
            print('expert',prior,eta,'main',sm,'long',sl,flush=True)

    # ---- ④ 微策略池规模 (24h, Top2调度) ----
    reg=json.load(open('/home/hatch/workspace/gold-quant-app/hunter-reports/micro-strategy-registry-v2-20261209.json'))
    sel=[x for x in reg['strategies'] if x['long']['grade'] in ('A','B')]
    def rank_key(x):
        return (0 if x['long']['grade']=='A' else 1, -(x['long'].get('oos_pf') or 0), -(x['long'].get('pf') or 0))
    sel_sorted=sorted(sel,key=rank_key)
    print('micro selected',len(sel_sorted),flush=True)
    # 市场: H1主/长, H4主/长
    mt4,mb4=v2.resample(mm.times,mm.bars,4); mm4=v1.Market(mt4,mb4)
    lt4,lb4=v2.resample(lm.times,lm.bars,4); lm4=v1.Market(lt4,lb4)
    markets={('H1','main'):mm,('H1','long'):lm,('H4','main'):mm4,('H4','long'):lm4}
    # 段区间(二分查找入场时间归段)
    def seg_intervals(segs):
        starts=[v2.parse_t(s['start_time']) for s in segs]
        ends=[v2.parse_t(s['end_time']) for s in segs]
        return starts,ends
    intervals={'main':seg_intervals(seg24_main),'long':seg_intervals(seg24_long)}
    # 每微策略每数据集的段pnl向量
    micro_pnl={}  # id -> {'main':np.array,'long':np.array}
    for x in sel_sorted:
        mid=x['id']
        base_id=mid
        if x['tf']=='H4':
            base_id=re.sub(r'^H4-','',mid); base_id=re.sub(r'-(fixed|trail|breakeven)$','',base_id)
        entry={}
        for ds in ['main','long']:
            m=markets[(x['tf'],ds)]
            sig,slm=v2.micro_signal(m,base_id)
            trades=v2.run_trades_v2(m,sig,slm,x.get('exit','fixed'))
            segs=seg24_main if ds=='main' else seg24_long
            starts,ends=intervals[ds]
            vec=np.zeros(len(segs))
            for (ei,xi,d,p) in trades:
                et=m.times[ei]
                j=bisect.bisect_right(starts,et)-1
                if 0<=j<len(segs) and et<ends[j]:
                    vec[j]+=p
            entry[ds]=vec
        micro_pnl[mid]=entry
    print('micro pnl matrix done',flush=True)

    def micro_dispatch(target_segs,target_ds,pool_ids,topn=2):
        # 池=主+长全部段(带各自pnl向量行), 按end<=start过滤
        pool=[]
        for ds,segs in [('main',seg24_main),('long',seg24_long)]:
            for si,s in enumerate(segs):
                pool.append((v2.parse_t(s['end_time']),ds,si,s))
        pool.sort(key=lambda z:z[0])
        pool_ends=[z[0] for z in pool]
        Xall=np.array([[z[3]['allfeats'][f] for f in FEATS] for z in pool],float)
        # pnl矩阵: 行=池段, 列=pool_ids
        P=np.zeros((len(pool),len(pool_ids)))
        for cj,mid in enumerate(pool_ids):
            for ri,(et,ds,si,s) in enumerate(pool):
                P[ri,cj]=micro_pnl[mid][ds][si]
        # 目标段自身pnl
        results=[]; prev_w=None; prev_choice=None
        for s in target_segs:
            t0=v2.parse_t(s['start_time'])
            lib_n=bisect.bisect_right(pool_ends,t0)
            if lib_n<30: continue
            X=Xall[:lib_n]
            mu=X.mean(0); sd=X.std(0); sd[sd==0]=1.0
            q=np.array([s['allfeats'][f] for f in FEATS],float)
            d=np.sqrt((((X-q)/sd)**2).sum(1))
            idx=np.argsort(d)[:10]
            w=1.0/(1.0+d[idx])
            scores=(w[:,None]*P[idx]).sum(0)/w.sum()
            ranked=list(np.argsort(-scores))
            best=float(scores[ranked[0]])
            neigh_bestneg=float(np.mean([max(P[j])<=0 for j in idx]))
            go_cash=(best<=0 and neigh_bestneg>=0.6)
            # 目标段在自身数据集中的序号
            t_idx=(seg24_main if target_ds=='main' else seg24_long).index(s)
            seg_vec=np.array([micro_pnl[mid][target_ds][t_idx] for mid in pool_ids])
            if go_cash:
                alloc=np.zeros(len(pool_ids)); choice=['cash']; realized=0.0
            else:
                chosen=[j for j in ranked[:topn] if scores[j]>0] or [ranked[0]]
                alloc=np.zeros(len(pool_ids))
                for j in chosen: alloc[j]=1.0/len(chosen)
                choice=[pool_ids[j] for j in chosen]
                realized=float(alloc@seg_vec)
            turnover=float(np.abs(alloc-prev_w).sum()/2) if prev_w is not None else 0.0
            oracle_j=int(np.argmax(seg_vec))
            results.append({'time':s['start_time'],'choice':choice,'realized':realized,
                            'oracle':pool_ids[oracle_j] if seg_vec[oracle_j]>0 else 'cash',
                            'oracle_pnl':max(float(seg_vec[oracle_j]),0.0),
                            'turnover':turnover,'switched':1 if prev_choice is not None and set(choice)!=set(prev_choice) else 0,
                            'cash':go_cash})
            prev_w=alloc; prev_choice=choice
        return results

    out['micro_pool']={}
    for pool_size in [175,50,20]:
        ids=[x['id'] for x in sel_sorted[:pool_size]]
        rm=micro_dispatch(seg24_main[30:],'main',ids,topn=2)
        rl=micro_dispatch(seg24_long[30:],'long',ids,topn=2)
        sm,sl=summarize(rm),summarize(rl)
        out['micro_pool'][str(pool_size)]={'main':sm,'long':sl}
        print('micro_pool',pool_size,'main',sm,'long',sl,flush=True)
    # 附: 微策略Top-K (175池)
    out['micro_topk']={}
    ids175=[x['id'] for x in sel_sorted]
    for K in [1,3,5]:
        rm=micro_dispatch(seg24_main[30:],'main',ids175,topn=K)
        rl=micro_dispatch(seg24_long[30:],'long',ids175,topn=K)
        sm,sl=summarize(rm),summarize(rl)
        out['micro_topk'][str(K)]={'main':sm,'long':sl}
        print('micro_topk',K,'main',sm,'long',sl,flush=True)

    with open('/tmp/soak_granularity_result.json','w') as f:
        json.dump(out,f,ensure_ascii=False,indent=1)
    print('DONE')

if __name__=='__main__':
    main()
