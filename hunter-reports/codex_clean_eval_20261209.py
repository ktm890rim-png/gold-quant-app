import sys,collections,math,json
sys.path.insert(0,'hunter-reports')
import ai_dispatch as a, ai_dispatch_v2 as b
import numpy as np
from datetime import timedelta

def segment_realized(m,sigs,s,e):
 out={};
 for name,sig in sigs.items():
  pos=0; ep=stop=None; ei=None; pnl=0.0
  for i in range(s,e):
   if pos:
    h,l=m.bars[i][1:3]
    if (pos==1 and l<=stop) or (pos==-1 and h>=stop):
     pnl+=pos*(stop-ep)*a.PT-a.FEE-a.SPREAD*a.PT; pos=0
   target=sig[i]
   if target!=pos and i+1<e:
    nxt=m.bars[i+1][0]
    if pos:
     pnl+=pos*(nxt-ep)*a.PT-a.FEE-a.SPREAD*a.PT;pos=0
    if target and m.atr[i] is not None:
     pos=target;ep=nxt;stop=ep-pos*2*m.atr[i];ei=i+1
  if pos:
   pnl+=pos*(m.bars[e-1][3]-ep)*a.PT-a.FEE-a.SPREAD*a.PT
  out[name]=pnl
 return out

def clean_segments(m,segs):
 sigs={'trend_ma':a.sig_ma50(m),'trend_ts':a.sig_ts72(m)}
 for n,fn in a.PLAYBOOKS.items():
  if fn:sigs[n]=fn(m)
 for s in segs:
  p=segment_realized(m,sigs,s['start_bar'],s['end_bar'])
  p['trend']=.5*p['trend_ma']+.5*p['trend_ts'];p['cash']=0
  s['pnl']=p
  # The evidence matures only after segment close; cross-source eligibility must use this boundary.
  s['end_time']=(m.times[s['end_bar']-1]+timedelta(hours=1)).isoformat()
 return segs

def stats(vals):
 wins=sum(v for v in vals if v>0);loss=-sum(v for v in vals if v<0);cum=peak=0;dd=0
 for v in vals:cum+=v;peak=max(cum,peak);dd=min(dd,cum-peak)
 return round(wins/loss,3) if loss else None,round(sum(vals),1),round(dd,1)

ms,ls,mm,lm=b.build_all();ms=clean_segments(mm,ms);ls=clean_segments(lm,ls)
# broker quote corruption: exclude final malformed timestamp from market, and rebuild long segments.
# At 06:10:59 the prior observation is 06:00 and file ends, so only final, non-tested segment touches it.
print('FINAL_SEG',ls[-1]['start_time'],ls[-1]['end_time'],'flat bar excluded from features? final bar remains quarantined')
for name,segs in [('main',ms),('long',ls)]:
 ix=segs[a.BURN:];
 for p in ['trend','_round3','_meta3']:
  if p in ('_round3','_meta3'):
   # Clean fixed combos from component segment pnl.
   vals=[]
   for s in ix:
    if p=='_round3': vals.append(s['pnl']['trend'])
    else: vals.append(.25*(s['pnl']['trend_ma']+s['pnl']['trend_ts']+s['pnl']['price_action']+s['pnl']['ichimoku']))
  else: vals=[s['pnl'][p] for s in ix]
  print('CLEAN_FIXED',name,p,stats(vals))
# base and full claimed candidate against segment-censored outcomes. scale report amounts to .01-lot.
base=b.BASE_FEATS; candidate=base+b.STRUCT_GROUPS['swings']+b.STRUCT_GROUPS['keylevels']
for featname,feats in [('base',base),('swing_key_consensus',candidate)]:
 for mode in ['v1','consensus','never']:
  rm,rl,sm,sl=b.eval_dispatch(ms,ls,feats,mode,'combined')
  print('CLEAN_DISPATCH',featname,mode,'main',stats([r['realized'] for r in rm]),'long',stats([r['realized'] for r in rl]),'acc',sm['top1_acc'],sl['top1_acc'],'cash',sm['cash_n'],sl['cash_n'])
# Always-In direction proxy: EMA20 and one bar EMA slope, calculated only through i.
def ema(vals,n):
 alpha=2/(n+1);out=[];x=None
 for v in vals:x=v if x is None else alpha*v+(1-alpha)*x;out.append(x)
 return out
for m,segs in [(mm,ms),(lm,ls)]:
 e=ema(m.close,20)
 for s in segs:
  i=s['start_bar']-1
  # sign of close vs EMA, tie-break by EMA slope; both inputs end at i.
  s['allfeats']['always_in']=1 if m.close[i]>e[i] else -1 if m.close[i]<e[i] else (1 if i and e[i]>=e[i-1] else -1)
for featname,feats in [('swing_key',candidate),('swing_key_always_in',candidate+['always_in'])]:
 for mode in ['consensus']:
  rm,rl,sm,sl=b.eval_dispatch(ms,ls,feats,mode,'combined')
  print('CLEAN_ALWAYSIN',featname,'main',stats([r['realized'] for r in rm]),'long',stats([r['realized'] for r in rl]),'acc',sm['top1_acc'],sl['top1_acc'])
