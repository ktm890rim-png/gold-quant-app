from pathlib import Path
import sys, gzip
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import json,numpy as np,pandas as pd
from backend.app.strategies.user_lib.ultra_b import UltraBStrategy
from backend.app.strategies.user_lib.pro_dyn_g2_causal import ProDynG2CausalStrategy
rng=np.random.default_rng(52001);fixtures=[]
for k in range(24):
 c=3000+np.cumsum(rng.normal(0,2,500));o=np.r_[c[0],c[:-1]];hi=np.maximum(o,c)+rng.uniform(.1,1,500);lo=np.minimum(o,c)-rng.uniform(.1,1,500)
 df=pd.DataFrame(dict(time=np.arange(500)*300+1799000100,open=o,high=hi,low=lo,close=c,volume=0));expected={}
 for key,cls,lot in [('ultra_b',UltraBStrategy,'intended_lot'),('pro_dyn_g2_causal',ProDynG2CausalStrategy,'requested_lot')]:
  out=cls(52001).generate_signals(df);expected[key]=[dict(idx=i,dir=int(r.signal),stop=float(r.sl_price),tp=float(r.tp_price),lot=float(r[lot]),kind=r.signal_kind) for i,r in out.iterrows() if r.signal]
 fixtures.append(dict(bars=df.to_dict('records'),expected=expected))
with gzip.open(Path(__file__).parent / 'fixtures/wlive-python-reference.json.gz','wt') as f:json.dump(fixtures,f,separators=(',',':'))
print('Python reference signals',sum(len(x) for f in fixtures for x in f['expected'].values()))
