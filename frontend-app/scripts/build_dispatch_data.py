"""Rebuild audited segment-censored raw-0.02-lot data; offline, no order I/O.

Run from any cwd: python3 frontend-app/scripts/build_dispatch_data.py
Requires the original main M5 and long H1 CSVs at ai_dispatch.py DATA_* paths.
Original v2 archive remains immutable for provenance and delta comparisons.
"""
import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('dispatch_v3', ROOT/'hunter-reports/ai_dispatch_v3.py')
v3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v3)
v1 = v3.v1
OUT = ROOT/'frontend-app/src/Strategy/dispatch/data'
FIX = ROOT/'frontend-app/tests/fixtures'
VERSION = 'segment-censored-v3-base-20261209'
CONFIG = dict(k=10, weight='inv', topn=2, cash='v1', shrink=0.2)

def write(path, value):
    path.write_text(json.dumps(value, separators=(',', ':'), ensure_ascii=False)+'\n')

def sign(x):
    return (x > 0) - (x < 0)

archive = json.loads((ROOT/'hunter-reports/experience-library-v2-20261209.json').read_text())
features = v3.BASE
markets = {}
rows = []
audits = {}
for source, loader, path in [('main_M5_H1', v3.load_main_h1, v1.DATA_MAIN), ('long_H1', v3.load_clean_h1, v1.DATA_LONG)]:
    times, bars, audit = loader(path)
    m = v1.Market(times, bars)
    markets[source] = (times, bars, m)
    audits[source] = {**audit, 'rows': len(bars), 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}
    rows.extend(v3.build_segments(m, source))
assert len(rows) == len(archive['segments']) == 591
segments = []
deltas = {}
for row, old in zip(rows, archive['segments']):
    assert (row['source'], row['start_time'], row['end_time']) == (old['source'], old['start_time'], old['end_time'])
    fp = {k: row['fingerprint'][k] for k in features}
    assert fp == {k: old['fingerprint'][k] for k in features}
    pnl = {p: row['pnl'][p] for p in v1.PLAYBOOKS}
    pnl['cash'] = 0.0
    segments.append(dict(source=row['source'], start_time=row['start_time'], end_time=row['end_time'], allfeats=fp, pnl=pnl))
    stats = deltas.setdefault(row['source'], dict(segments=0, changed_segments=0, sign_changed_segments=0, cells_changed=0, cells_sign_changed=0, absolute_delta=0.0, signed_delta=0.0, max_absolute_delta=0.0, by_playbook={}))
    stats['segments'] += 1
    changed = flipped = False
    for p, value in pnl.items():
        before = old['pnl_by_playbook_U'][p]
        delta = abs(value-before)
        c = delta > 1e-6
        f = sign(value) != sign(before)
        changed |= c
        flipped |= f
        stats['cells_changed'] += c
        stats['cells_sign_changed'] += f
        stats['absolute_delta'] += delta
        stats['signed_delta'] += value-before
        stats['max_absolute_delta'] = max(stats['max_absolute_delta'], delta)
        ps = stats['by_playbook'].setdefault(p, dict(changed=0, sign_changed=0))
        ps['changed'] += c
        ps['sign_changed'] += f
    stats['changed_segments'] += changed
    stats['sign_changed_segments'] += flipped
metadata = dict(version=VERSION, units='USD at 0.02 lot raw; no 0.5 report scaling', label_rule='v3: flat start; close signal/next open; 2ATR stop; final close liquidation', status='provisional research baseline; 38-config IS winner; reverse nested PF0.97; no superiority claim', config=CONFIG)
library = dict(**metadata, features=features, segments=segments)
write(ROOT/'hunter-reports/experience-library-v3-20261209.json', library)
write(ROOT/'hunter-reports/dispatch-label-deltas-20261209.json', dict(**metadata, data_audit=audits, delta_tolerance=1e-6, deltas=deltas))
write(OUT/'experience.json', library)
r = json.loads((ROOT/'hunter-reports/micro-strategy-registry-v3-20261209.json').read_text())
write(OUT/'registry.json', {**{k:r[k] for k in ['total','core','watch','C']}, 'strategies':[{k:s.get(k) for k in ['id','family','tf','exit','rule']} for s in r['strategies'] if s['tier_v3']=='core']})
times,bars,_ = markets['main_M5_H1']
write(OUT/'seed.json', [dict(time=int(t.timestamp()), open=b[0], high=b[1], low=b[2], close=b[3], volume=0, provenance='seed') for t,b in zip(times[-720:],bars[-720:])])
fixtures = []
def fixture(target, pool, custom=False):
    result = v3.dispatch([target], pool, features, **CONFIG)
    if result:
        x = result[0]
        fixtures.append(dict(target=target, features=features, choice=x['choice'], flat=x['choice']==['cash'], scores=x['scores'], **({'pool':pool} if custom else {})))
# All eligible archived targets, plus controlled cash/negative-Top2/prior cases.
for target in segments:
    fixture(target, segments)
for values in [(-3,-2,-1), (2,-2,-1), (0,0,0), (2,2,2)]:
    pool = [{**s, 'pnl':dict(zip(v3.PLAYBOOKS,values))} for s in segments[:40]]
    fixture({**segments[-1], 'start_time':'2027-01-01T00:00:00Z'}, pool, True)
# Distance-boundary ties must use chronological stable pool order in both languages.
x = [0,2,1,1,1,2,0,2,0,0,1,2,2,2,2,2,1,0,2,1,1,1,0,2,2,1,1,2,1,1]
tie_pool = [{**segments[0], 'end_time':'2020-01-01T00:00:00Z', 'allfeats':{k:(value if k==features[0] else 0) for k in features}, 'pnl':{'trend':100 if i in [25,26] else -1, 'ichimoku':1, 'price_action':.5}} for i,value in enumerate(x)]
fixture({**segments[-1], 'start_time':'2027-01-01T00:00:00Z', 'allfeats':{k:0 for k in features}}, tie_pool, True)
write(FIX/'dispatch-parity.json', fixtures)
m = v1.Market(times[-720:], bars[-720:])
sigs = {'ma50':v1.sig_ma50(m), 'ts72':v1.sig_ts72(m), 'ichimoku':v1.sig_ichimoku(m), 'price_action':v1.sig_pa(m), 'mean_reversion':v1.sig_meanrev(m), 'breakout':v1.sig_breakout(m), 'smc':v1.sig_smc(m)}
write(FIX/'dispatch-market-parity.json', [dict(i=i, fp={k:v1.fingerprint(m,i)[k] for k in features}, signals={k:v[i] for k,v in sigs.items()}) for i in range(120,720)])
segment_refs = []
for start,end in [(120,144),(350,374),(500,524),(600,624),(718,720)]:
    p = {k:v3.segment_run(m,s,start,end)[0] for k,s in sigs.items()}
    p['trend'] = (p.pop('ma50')+p.pop('ts72'))/2
    p['cash'] = 0.0
    segment_refs.append(dict(start=start,end=end,pnl=p))
write(FIX/'dispatch-segment-parity.json', segment_refs)
print(json.dumps(dict(segments=len(segments), fixtures=len(fixtures), deltas=deltas), indent=2))
