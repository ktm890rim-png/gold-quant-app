#!/usr/bin/env python3
"""审核中心第2轮: IS一致性门重评175池+Brooks入册v3 + Top3仓位层盲测。
预注册见 audit-prereg-20261209-r2.md。结果写 audit-r2-result.json 与登记册v3。"""
import json, math, time
from collections import Counter
from datetime import timedelta
import importlib.util
spec=importlib.util.spec_from_file_location("v2","/home/hatch/workspace/gold-quant-app/hunter-reports/ai_dispatch_v2.py")
v2=importlib.util.module_from_spec(spec); spec.loader.exec_module(v2)
BASE="/home/hatch/workspace/gold-quant-app/hunter-reports/"
out={}; t0=time.time()

def tier_of(grade,is_pf,full_pf):
    if grade not in ('A','B'): return 'C'
    ok_is=(is_pf or 0)>=1.0; ok_full=(full_pf or 0)>=1.1
    if ok_is and ok_full: return 'core'
    if ok_is or ok_full: return 'watch'
    return 'C'

# ---------- 1. 登记册全量重算 + IS门 ----------
reg=json.load(open(BASE+"micro-strategy-registry-v2-20261209.json"))
main_seg,long_seg,mm,lm=v2.build_all()
lt4,lb4=v2.resample(lm.times,lm.bars,4); lm4=v2.v1.Market(lt4,lb4)
mismatch=[]; tiers=Counter(); downgrades=[]; watch=[]; core=[]
v3_strats=[]
for x in reg['strategies']:
    y=dict(x)
    if x['tf']=='M15':
        g={'grade':'C','is_pf':None,'pf':None,'oos_pf':None,'oos_trades':0}
    else:
        market=lm4 if x['tf']=='H4' else lm
        mid=x['rule'].split(' exit=')[0] if x['tf']=='H4' else x['id']
        sig,slm=v2.micro_signal(market,mid)
        g=v2.grade_trades(v2.run_trades_v2(market,sig,slm,x.get('exit','fixed')),len(market.bars))
        # 与登记值逐项核对 (容差0.011, 登记为2位小数)
        for k_reg,k_new in [('grade','grade'),('is_pf','is_pf'),('pf','pf'),('oos_pf','oos_pf'),('oos_trades','oos_trades')]:
            a,b=x['long'].get(k_reg),g.get(k_new)
            bad = (a!=b) if k_reg in ('grade','oos_trades') else (a is None)!=(b is None) or (a is not None and abs(a-b)>0.011)
            if bad: mismatch.append({'id':x['id'],'field':k_reg,'registered':a,'recomputed':b})
    t=tier_of(g['grade'],g.get('is_pf'),g.get('pf'))
    tiers[t]+=1
    old=x['long']['grade']
    reason=''
    if old in ('A','B') and t=='C':
        reason=f"IS门双挂: IS PF{g.get('is_pf')}<1.0 且全样本PF{g.get('pf')}<1.1 (OOS PF{g.get('oos_pf')})"
        downgrades.append({'id':x['id'],'tf':x['tf'],'family':x['family'],'old':old,
                           'is_pf':g.get('is_pf'),'full_pf':g.get('pf'),'oos_pf':g.get('oos_pf'),'oos_trades':g.get('oos_trades')})
    elif old in ('A','B') and t=='watch':
        reason=f"IS门只过一条: IS PF{g.get('is_pf')} / 全样本PF{g.get('pf')} (门 IS>=1.0 且 全>=1.1)"
        watch.append({'id':x['id'],'tf':x['tf'],'family':x['family'],'old':old,
                      'is_pf':g.get('is_pf'),'full_pf':g.get('pf'),'oos_pf':g.get('oos_pf'),'oos_trades':g.get('oos_trades')})
    elif t=='core':
        core.append(x['id']); reason=f"IS门双过: IS PF{g.get('is_pf')} / 全样本PF{g.get('pf')}"
    y['tier_v3']=t; y['tier_reason']=reason
    y['long_recomputed']={k:g.get(k) for k in ('grade','is_pf','pf','oos_pf','oos_trades','trades','net','maxdd')}
    v3_strats.append(y)

# Brooks 6 入册 (long_H1 云门版同门裁决)
brooks=json.load(open(BASE+"micro-strategy-brooks-20261209.json"))
brooks_rows=[]
for s in brooks['strategies']:
    r=s['results'].get('long_H1|cloud=on') or {}
    # 现行门按长数据OOS重判, 不沿用原grade标签
    oos_pf,oos_n=r.get('oos_pf'),r.get('oos_trades') or 0
    grade='A' if (oos_pf and oos_pf>1.2 and oos_n>=30) else 'B' if (oos_pf and oos_pf>1.0 and oos_n>=20) else 'C'
    t=tier_of(grade,r.get('is_pf'),r.get('pf'))
    tiers[t]+=1
    row={'id':s['id'],'family':'brooks_price_action','tf':'H1','rule':s['rule'],
         'source':'micro-strategy-brooks-20261209.json (long_H1|cloud=on, 2R目标引擎)',
         'long':{'grade':grade,'is_pf':r.get('is_pf'),'pf':r.get('pf'),'oos_pf':oos_pf,
                 'oos_trades':oos_n,'trades':r.get('trades'),'net':r.get('net'),'maxdd':r.get('maxdd')},
         'tier_v3':t,
         'tier_reason':(f"IS门: IS PF{r.get('is_pf')} / 全样本PF{r.get('pf')} -> {t}") if grade in 'AB' else f"OOS门未过 (OOS PF{oos_pf}/{oos_n}笔) -> C"}
    brooks_rows.append({'id':s['id'],'grade_by_gate':grade,'tier':t,'is_pf':r.get('is_pf'),
                        'full_pf':r.get('pf'),'oos_pf':oos_pf,'oos_trades':oos_n})
    v3_strats.append(row)

core_fam=Counter(x['family'] for x in v3_strats if x['tier_v3']=='core')
watch_fam=Counter(x['family'] for x in v3_strats if x['tier_v3']=='watch')
core_tf=Counter(x['tf'] for x in v3_strats if x['tier_v3']=='core')
out['registry']={'total_v3':len(v3_strats),'tiers':dict(tiers),
  'core_n':tiers['core'],'watch_n':tiers['watch'],'c_n':tiers['C'],
  'downgrade_to_C_n':len(downgrades),'downgrades':downgrades,
  'watch_from_AB_n':len(watch),'watch':watch,
  'core_family':dict(core_fam),'watch_family':dict(watch_fam),'core_tf':dict(core_tf),
  'mismatch_n':len(mismatch),'mismatches':mismatch[:20],'brooks':brooks_rows}
print('registry tiers',dict(tiers),'mismatch',len(mismatch),flush=True)
print('core_fam',dict(core_fam),'core_tf',dict(core_tf),flush=True)

v3={'note':'审核中心第2轮 2026-12-09: IS一致性门(IS PF>=1.0 且 全样本PF>=1.1, 长数据)分层 core/watch/C; '
           'core=调度候选池, watch=登记观察不进池, C=淘汰/待验证。源登记册v2未改。',
    'total':len(v3_strats),'core':tiers['core'],'watch':tiers['watch'],'C':tiers['C'],
    'strategies':v3_strats}
json.dump(v3,open(BASE+"micro-strategy-registry-v3-20261209.json",'w'),ensure_ascii=False,indent=1)

# ---------- 2. 经验库完整性 + embargo72 ----------
exp=json.load(open(BASE+"experience-library-v2-20261209.json")); segs=exp['segments']
keys=[(s['source'],s['start_time']) for s in segs]
out['exp_lib']={'n':len(segs),'dup_keys':len(keys)-len(set(keys)),
  'bad_time':sum(1 for s in segs if s['end_time']<=s['start_time']),
  'nan_inf':sum(1 for s in segs for v in list(s['fingerprint'].values())+list(s['structural'].values())
                if isinstance(v,float) and (math.isnan(v) or math.isinf(v)))}
print('exp_lib',out['exp_lib'],flush=True)

feats=v2.BASE_FEATS+v2.STRUCT_GROUPS['swings']+v2.STRUCT_GROUPS['keylevels']
r_main,r_long,sm,sl=v2.eval_dispatch(main_seg,long_seg,feats,'consensus','combined')
out['baseline']={'main':{k:sm[k] for k in ('pf','net','maxdd','segments')},
                 'long':{k:sl[k] for k in ('pf','net','maxdd','segments')}}
pool=[]
for s in main_seg+long_seg:
    c=dict(s); c['end_time']=(v2.parse_t(s['end_time'])+timedelta(hours=72)).isoformat(); pool.append(c)
em=v2.dispatch_stats(v2.dispatch_v2(main_seg[v2.BURN:],pool,feats,'consensus'))
el=v2.dispatch_stats(v2.dispatch_v2(long_seg[v2.BURN:],pool,feats,'consensus'))
out['embargo72']={'main_pf':em['pf'],'long_pf':el['pf']}
print('baseline',out['baseline'],'embargo72',out['embargo72'],flush=True)

# ---------- 3. Top3 仓位层 ----------
def seg_stats(vals,times):
    st=v2.series_stats(vals,times)
    return {k:st[k] for k in ('pf','net','maxdd','worst_month','opening30_low')}
def report(res,segs,scale_fn):
    # res 与 segs[BURN:] 一一对应 (dispatch_v2 跳过 lib<BURN 的段; combined池下首段即够, 以time对齐校验)
    tgt=segs[v2.BURN:]
    assert len(res)==len(tgt) and all(r['time']==s['start_time'] for r,s in zip(res,tgt)), (len(res),len(tgt))
    vals=[r['realized']*scale_fn(s['fingerprint']['atr_pct'])/2.0 for r,s in zip(res,tgt)]  # /2 -> 0.01手等效
    times=[r['time'] for r in res]; n=len(vals); cut=int(n*0.7)
    scales=[scale_fn(s['fingerprint']['atr_pct']) for s in tgt]
    return {'full':seg_stats(vals,times),'is':seg_stats(vals[:cut],times[:cut]),
            'oos':seg_stats(vals[cut:],times[cut:]),
            'avg_scale':round(sum(scales)/len(scales),3),
            'scale_min':round(min(scales),3),'scale_max':round(max(scales),3)}
variants={
 'baseline':lambda p:1.0,
 'V1_derisk_only':lambda p:max(0.5,min(1.0,1.5-p)),
 'V2_vol_target':lambda p:max(0.5,min(1.25,1.25-0.75*p)),
 'V3_highvol_half':lambda p:0.5 if p>=0.8 else 1.0,
}
pos={}
for name,fn in variants.items():
    pos[name]={'main':report(r_main,main_seg,fn),'long':report(r_long,long_seg,fn)}
    print(name,'main',pos[name]['main']['full'],'long',pos[name]['long']['full'],
          'long_oos_pf',pos[name]['long']['oos']['pf'],'avg_scale',pos[name]['long']['avg_scale'],flush=True)
# 采纳规则 (预注册写死)
base=pos['baseline']; verdict={}
for name in variants:
    if name=='baseline': continue
    v=pos[name]
    dd_imp=(abs(base['long']['full']['maxdd'])-abs(v['long']['full']['maxdd']))/abs(base['long']['full']['maxdd'])
    net_keep=v['long']['full']['net']/base['long']['full']['net']
    main_dd_worse=(abs(v['main']['full']['maxdd'])-abs(base['main']['full']['maxdd']))/abs(base['main']['full']['maxdd'])
    oos_ok=(v['long']['oos']['pf'] or 0)>=(base['long']['oos']['pf'] or 0)
    verdict[name]={'long_dd_improve_pct':round(dd_imp*100,1),'long_net_keep_pct':round(net_keep*100,1),
      'main_dd_worse_pct':round(main_dd_worse*100,1),'long_oos_pf_ok':oos_ok,
      'adopt_candidate':bool(dd_imp>=0.15 and net_keep>=0.85 and main_dd_worse<=0.10 and oos_ok)}
out['position_layer']={'variants':pos,'verdict':verdict}
print('verdict',json.dumps(verdict,ensure_ascii=False),flush=True)
out['elapsed_s']=round(time.time()-t0,1)
json.dump(out,open(BASE+"audit-r2-result.json",'w'),ensure_ascii=False,indent=1)
print('DONE',out['elapsed_s'],'s')
