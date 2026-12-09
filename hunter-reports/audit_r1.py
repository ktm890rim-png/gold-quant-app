#!/usr/bin/env python3
"""审核中心第1轮: 登记册全量复现 + 经验库完整性 + embargo/置换泄漏检查 + 多重检验(DSR/t)。
预注册见 audit-prereg-20261209-r1.md。只读材料, 结果写 audit-r1-result.json。"""
import json, math, random, statistics, time
from collections import Counter
from datetime import timedelta
import importlib.util
import numpy as np
spec=importlib.util.spec_from_file_location("v2","/home/hatch/workspace/gold-quant-app/hunter-reports/ai_dispatch_v2.py")
v2=importlib.util.module_from_spec(spec); spec.loader.exec_module(v2)
BASE="/home/hatch/workspace/gold-quant-app/hunter-reports/"
out={}
t0=time.time()

# ---------- 1. 经验库完整性 ----------
exp=json.load(open(BASE+"experience-library-v2-20261209.json"))
segs=exp['segments']
keys=[(s['source'],s['start_time']) for s in segs]
bad_time=sum(1 for s in segs if s['end_time']<=s['start_time'])
nan=sum(1 for s in segs for v in list(s['fingerprint'].values())+list(s['structural'].values())
        if isinstance(v,float) and (math.isnan(v) or math.isinf(v)))
best_bad=sum(1 for s in segs if max(s['pnl_by_playbook_U'],key=s['pnl_by_playbook_U'].get)!=s['best_playbook'])
pnl_keys=Counter(tuple(sorted(s['pnl_by_playbook_U'].keys())) for s in segs)
overlap=0
main_t=sorted((s['start_time'],s['end_time']) for s in segs if s['source']=='main_M5_H1')
long_t=sorted((s['start_time'],s['end_time']) for s in segs if s['source']=='long_H1')
out['exp_lib']={'n':len(segs),'dup_keys':len(keys)-len(set(keys)),'bad_time':bad_time,'nan_inf_feats':nan,
  'best_mismatch':best_bad,'pnl_keysets':len(pnl_keys),
  'main_range':[main_t[0][0],main_t[-1][1]],'long_range':[long_t[0][0],long_t[-1][1]],
  'sources':dict(Counter(s['source'] for s in segs))}
print('exp_lib',out['exp_lib'],flush=True)

# ---------- 2. 登记册全量重算复现 ----------
reg=json.load(open(BASE+"micro-strategy-registry-v2-20261209.json"))
main_seg,long_seg,mm,lm=v2.build_all()
lt4,lb4=v2.resample(lm.times,lm.bars,4); lm4=v2.v1.Market(lt4,lb4)
changes=[]; grade_now=Counter(); sel_now=0; checked=0
for x in reg['strategies']:
    if x['tf']=='M15':
        g={'grade':'C'}  # 无长数据, 规则即C
    else:
        market=lm4 if x['tf']=='H4' else lm
        mid=x['id']
        if x['tf']=='H4': mid=mid[3:].rsplit('-',1)[0] if False else x['rule'].split(' exit=')[0]
        sig,slm=v2.micro_signal(market,mid)
        g=v2.grade_trades(v2.run_trades_v2(market,sig,slm,x.get('exit','fixed')),len(market.bars))
        checked+=1
    grade_now[g['grade']]+=1
    if g['grade'] in ('A','B'): sel_now+=1
    old=x['long']['grade']
    if g['grade']!=old:
        changes.append({'id':x['id'],'tf':x['tf'],'old':old,'new':g['grade'],
                        'old_oos_pf':x['long'].get('oos_pf'),'new_oos_pf':g.get('oos_pf'),
                        'old_oos_trades':x['long'].get('oos_trades'),'new_oos_trades':g.get('oos_trades')})
out['registry']={'total':reg['total'],'selected_AB_registered':reg['selected_AB'],
  'recomputed_checked':checked,'grades_now':dict(grade_now),'selected_now':sel_now,
  'grade_changes':changes}
print('registry', {k:v for k,v in out['registry'].items() if k!='grade_changes'},
      'changes',len(changes),flush=True)

# ---------- 3. 基线复现 + embargo + 置换 ----------
feats=v2.BASE_FEATS+v2.STRUCT_GROUPS['swings']+v2.STRUCT_GROUPS['keylevels']
r_main,r_long,sm,sl=v2.eval_dispatch(main_seg,long_seg,feats,'consensus','combined')
out['baseline']={'main':{k:sm[k] for k in ('pf','net','maxdd','segments','cash_n','cash_good')},
                 'long':{k:sl[k] for k in ('pf','net','maxdd','segments','cash_n','cash_good')}}
print('baseline',out['baseline'],flush=True)

def embargo_run(hours):
    pool=[]
    for s in main_seg+long_seg:
        c=dict(s); c['end_time']=(v2.parse_t(s['end_time'])+timedelta(hours=hours)).isoformat(); pool.append(c)
    rm=v2.dispatch_v2(main_seg[v2.BURN:],pool,feats,'consensus')
    rl=v2.dispatch_v2(long_seg[v2.BURN:],pool,feats,'consensus')
    a,b=v2.dispatch_stats(rm),v2.dispatch_stats(rl)
    return {'main_pf':a['pf'],'main_net':a['net'],'long_pf':b['pf'],'long_net':b['net']}
out['embargo']={str(h):embargo_run(h) for h in (72,168)}
print('embargo',out['embargo'],flush=True)

rng=random.Random(20261209)
perm_pfs=[]
pool0=main_seg+long_seg
for seed in range(20):
    pnls=[s['pnl'] for s in pool0]; rng.shuffle(pnls)
    pool=[]
    for s,p in zip(pool0,pnls):
        c=dict(s); c['pnl']=p; pool.append(c)
    rl=v2.dispatch_v2(long_seg[v2.BURN:],pool,feats,'consensus')
    perm_pfs.append(v2.dispatch_stats(rl)['pf'])
out['permutation_long']={'seeds':20,'pf_mean':round(statistics.mean(perm_pfs),3),
  'pf_sd':round(statistics.pstdev(perm_pfs),3),'pf_max':max(perm_pfs),'real_pf':sl['pf'],
  'real_above_all':sl['pf']>max(perm_pfs)}
print('permutation',out['permutation_long'],flush=True)

# ---------- 4. 多重检验: t(NW) + DSR ----------
def nw_t(vals,lag=5):
    x=np.array(vals,float); n=len(x); mu=x.mean(); e=x-mu
    var=(e@e)/n
    for L in range(1,lag+1):
        w=1-L/(lag+1); var+=2*w*(e[L:]@e[:-L])/n
    se=math.sqrt(max(var,1e-12)/n)
    return mu,se,mu/se

def dsr(vals,n_trials):
    x=np.array(vals,float); n=len(x)
    sr=x.mean()/x.std(ddof=1)  # 每段Sharpe
    g3=float(((x-x.mean())**3).mean()/x.std()**3)
    g4=float(((x-x.mean())**4).mean()/x.std()**4)
    from statistics import NormalDist
    nd=NormalDist(); emc=0.5772156649
    sr0=math.sqrt(1.0/n)*((1-emc)*nd.inv_cdf(1-1.0/n_trials)+emc*nd.inv_cdf(1-1.0/(n_trials*math.e))) if n_trials>1 else 0.0
    # 注: 上式以 Var(SR)≈1/n 近似(零假设), 标准DSR用试验间SR方差, 无逐试验SR留档故用此近似并标注
    denom=math.sqrt(max(1-g3*sr+(g4-1)/4*sr*sr,1e-9))
    z=(sr-sr0)*math.sqrt(n-1)/denom
    return {'sharpe_per_seg':round(float(sr),4),'skew':round(g3,3),'kurt':round(g4,3),
            'sr0_null_max':round(float(sr0),4),'dsr_prob':round(float(nd.cdf(z)),4),'z':round(float(z),3)}

def paired(res,segs,key):
    vals=[r['realized'] for r in res]
    fixed=[s['pnl'][key] for s in segs[v2.BURN:]]
    assert len(vals)==len(fixed)
    diff=[a-b for a,b in zip(vals,fixed)]
    mu,se,t=nw_t(diff)
    return {'diff_mean_per_seg':round(mu,2),'diff_total':round(sum(diff),1),'nw_t':round(t,3),
            'fixed_pf':v2.series_stats(fixed)['pf'],'fixed_net':round(sum(fixed),1)}

mt={}
for name,res,segs in [('main',r_main,main_seg),('long',r_long,long_seg)]:
    vals=[r['realized'] for r in res]
    mu,se,t=nw_t(vals)
    mt[name]={'n_seg':len(vals),'mean_per_seg':round(mu,2),'nw_t_vs0':round(t,3),
              'plain_t_vs0':round(mu/(statistics.pstdev(vals)/math.sqrt(len(vals))),3),
              'dsr_N74':dsr(vals,74),'dsr_N50':dsr(vals,50),'dsr_N100':dsr(vals,100),
              'vs_meta3':paired(res,segs,'_meta3'),'vs_round3':paired(res,segs,'_round3')}
out['multiple_testing']=mt
print('mt',json.dumps(mt,ensure_ascii=False),flush=True)

# ---------- 5. Brooks 入册评估 ----------
brooks=json.load(open(BASE+"micro-strategy-brooks-20261209.json"))
out['brooks']=[{'id':s['id'],'grade':s['grade'],'verdict':s['verdict']} for s in brooks['strategies']]
out['elapsed_s']=round(time.time()-t0,1)
json.dump(out,open(BASE+"audit-r1-result.json",'w'),ensure_ascii=False,indent=1)
print('DONE',out['elapsed_s'],'s')
