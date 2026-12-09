import sys,csv,math,statistics,collections,os
sys.path.insert(0,'hunter-reports')
import ai_dispatch as v1
import ai_dispatch_v2 as v2
from datetime import timedelta

def check(path,kind):
 rows=[]
 with open(path) as f:
  for r in csv.DictReader(f):
   t=v1.datetime.fromisoformat(r['time'])
   vals=[float(r[x]) for x in ('open','high','low','close')]
   rows.append((t,*vals))
 dup=collections.Counter(x[0] for x in rows)
 bad=[]
 for i,x in enumerate(rows):
  t,o,h,l,c=x
  if not all(math.isfinite(z) for z in (o,h,l,c)) or h<max(o,c,l) or l>min(o,c,h): bad.append((i,x,'ohlc'))
  if i and t<=rows[i-1][0]: bad.append((i,x,'time'))
 gaps=[]
 for i in range(1,len(rows)):
  dt=(rows[i][0]-rows[i-1][0]).total_seconds()
  if dt> (600 if kind=='M5' else 7200): gaps.append((i,rows[i-1][0],rows[i][0],dt))
 flats=[(i,x) for i,x in enumerate(rows) if x[1]==x[2]==x[3]==x[4]]
 return {'rows':len(rows),'duplicate_times':sum(n-1 for n in dup.values()),'bad_count':len(bad),'bad_sample':bad[:8], 'gaps_over_threshold':len(gaps),'gap_sample':gaps[:8],'flat_count':len(flats),'flat_sample':flats[:8], 'first':str(rows[0][0]),'last':str(rows[-1][0])}

mainp=v1.DATA_MAIN; longp=v1.DATA_LONG
print('DATA',check(mainp,'M5'));print('DATA',check(longp,'H1'))
ms,ls,mm,lm=v2.build_all()
print('SEGS',len(ms),len(ls),'BURN',v1.BURN)
for label,ss in [('main',ms),('long',ls)]:
 print('FIXED',label, {k:v2.fixed_stats(ss,k) for k in ('_round3','_meta3')})
for mode in ['v1','consensus']:
 for feats in [v2.BASE_FEATS, v2.BASE_FEATS+v2.STRUCT_GROUPS['swings']+v2.STRUCT_GROUPS['keylevels']]:
  rm,rl,sm,sl=v2.eval_dispatch(ms,ls,feats,mode,'combined')
  print('DISPATCH',mode,'feat',len(feats),'M', {k:sm[k] for k in ('segments','pf','net','maxdd','top1_acc','choice_contains_oracle')}, 'L',{k:sl[k] for k in ('segments','pf','net','maxdd','top1_acc','choice_contains_oracle')})
# Report cross-boundary open positions / trades extending beyond their segment. Run base three and count.
for label,m,segs in [('main',mm,ms),('long',lm,ls)]:
 sig=v1.sig_ma50(m)
 tr=v1.run_trades(m,sig)
 out=collections.Counter()
 for ei,xi,d,p in tr:
  for s in segs:
   if s['start_bar']<=ei<s['end_bar'] and xi>=s['end_bar']:out['cross']+=1
 print('CROSS',label,dict(out),'trades',len(tr))
