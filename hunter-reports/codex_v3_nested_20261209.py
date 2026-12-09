import sys,json,random
sys.path.insert(0,'hunter-reports')
import ai_dispatch_v3 as v

def halfstats(res,which):
 vals=[r['realized']*.5 for r in res]; n=len(vals); vals=vals[:n//2] if which==0 else vals[n//2:]
 w=sum(x for x in vals if x>0);l=-sum(x for x in vals if x<0);c=peak=dd=0
 for x in vals:c+=x;peak=max(peak,c);dd=min(dd,c-peak)
 return {'pf':round(w/l,3) if l else None,'net':round(sum(vals),1),'dd':round(dd,1),'n':len(vals)}
mt,mb,ma=v.load_main_h1(v.v1.DATA_MAIN); lt,lb,la=v.load_clean_h1(v.v1.DATA_LONG)
mm=v.v1.Market(mt,mb);lm=v.v1.Market(lt,lb);main=v.build_segments(mm,'main');long=v.build_segments(lm,'long')
configs=[]
for fn in ['base','swing_key','swing_key_always']:
 for k in [5,10,20]:
  for w in ['inv','exp']:
   for top in [1,2]:
    for cash in ['never','v1','consensus']:
     for sh in [0,.2]: configs.append({'feature':fn,'k':k,'weight':w,'topn':top,'cash':cash,'shrink':sh,'corr_control':False,'expert_eta':0})
# use exact same source? combined pool and no long selection
rows=[]
for c in configs:
 rm,rl,sm,sl=v.run_config(main,long,c)
 rows.append((c,rm,rl,sm,sl))
for train_half in [0,1]:
 def key(x):
  s=halfstats(x[1],train_half); return (s['pf'] if s['pf'] is not None else -99,s['net'])
 win=max(rows,key=key); eval_half=1-train_half
 print('NESTED',train_half,'chosen',win[0],'train',halfstats(win[1],train_half),'eval_main',halfstats(win[1],eval_half),'long',win[4])
# costs for selected predeclared from quick output
chosen={'feature':'base','k':10,'weight':'inv','topn':2,'cash':'v1','shrink':.2,'corr_control':False,'expert_eta':0}
for mult in [1,2,3]:
 v.v1.SPREAD=.30*mult
 mt,mb,_=v.load_main_h1(v.v1.DATA_MAIN);lt,lb,_=v.load_clean_h1(v.v1.DATA_LONG)
 mm=v.v1.Market(mt,mb);lm=v.v1.Market(lt,lb);m=v.build_segments(mm,'main');l=v.build_segments(lm,'long')
 rm,rl,sm,sl=v.run_config(m,l,chosen)
 print('COST',mult,sm,sl)
v.v1.SPREAD=.30
