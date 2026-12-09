import {expect,test} from 'bun:test';
import {decide,FEATURES,fingerprint,market,killReason,simulateSegment,advanceKillLatch,canResetKill} from '../src/Strategy/dispatch/engine';
import seed from '../src/Strategy/dispatch/data/seed.json';
import library from '../src/Strategy/dispatch/data/experience.json';
const target={start_time:'2030-01-01T00:00:00Z',allfeats:library.segments[0].allfeats};
const pool=Array.from({length:40},()=>({...library.segments[0],pnl:{trend:10,ichimoku:-1,price_action:-5}}));
test('v3 Top2 retains the negative second member',()=>{expect(decide(target,pool).choice).toEqual(['trend','ichimoku']);});
test('exactly original ten fingerprint features',()=>{expect(FEATURES.length).toBe(10);expect(Object.keys(fingerprint(market(seed),600))).toEqual(FEATURES);});
test('paired lag needs two completed non-overlapping 30-segment windows',()=>{
 const curve=Array.from({length:61},(_,i)=>({dispatch:500+i*5,fixed:500+i*15}));
 expect(killReason(curve.slice(0,60))).toBe('');expect(killReason(curve)).toContain('300');
 expect(killReason(curve.slice(0,31))).toBe('');
});
test('absolute portfolio drawdown cap independent of fixed drawdown',()=>{expect(killReason([{dispatch:500,fixed:500},{dispatch:449,fixed:400}])).toContain('50');});

import segmentRefs from './fixtures/dispatch-segment-parity.json';
test('segment replay exactly matches v3 final-close raw-0.02 outcomes',()=>{for(const ref of segmentRefs){const p=simulateSegment(seed,ref.start,ref.end,99999);for(const k of Object.keys(ref.pnl))expect(p[k]).toBeCloseTo(ref.pnl[k as keyof typeof ref.pnl],8);}});
test('latch survives recovery and needs 30 new completions plus external review',()=>{
 const curve=[{dispatch:500,fixed:500},{dispatch:449,fixed:500}];
 const latch=advanceKillLatch({reason:'',trippedAt:null},curve);
 expect(latch.reason).toContain('50');expect(latch.trippedAt).toBe(1);
 expect(advanceKillLatch(latch,[...curve,{dispatch:600,fixed:500}])).toEqual(latch);
 expect(canResetKill(latch,30,true)).toBe(false);
 expect(canResetKill(latch,31,false)).toBe(false);
 expect(canResetKill(latch,31,true)).toBe(true);
});
test('v1 cash ignores all-lose consensus when every score is negative',()=>{
 const p=pool.map((s,i)=>({...s,pnl:{trend:i%3===0?1:-10,ichimoku:i%3===1?1:-10,price_action:i%3===2?1:-10}}));
 const d=decide(target,p);expect(d.consensus).toBe(0);expect(d.flat).toBe(true);expect(d.choice).toEqual(['cash']);
});
test('prior uses all eligible rows and excludes future reward',()=>{
 const d=decide(target,pool);expect(d.scores.trend).toBeCloseTo(10,10);
 const future={...pool[0],end_time:'2040-01-01T00:00:00Z',pnl:{trend:1e9,ichimoku:1e9,price_action:1e9}};
 expect(decide(target,[...pool,future]).scores).toEqual(d.scores);
});
test('kill drawdown cap is strict; lag windows require both, only at boundaries',()=>{
 expect(killReason([{dispatch:500,fixed:500},{dispatch:450,fixed:999}])).toBe('');
 const c=Array.from({length:61},(_,i)=>({dispatch:500+i*5,fixed:500+i*15}));
 expect(killReason([...c,{dispatch:805,fixed:1415}])).toBe('');
 const one=c.map((p,i)=>({...p,fixed:i<=30?p.dispatch:p.dispatch+10*(i-30)}));
 expect(killReason(one)).toBe('');
});
test('base below-cloud distance keeps Python signed distance',()=>{
 const m=market(seed),i=600;m.sa[i]=100;m.sb[i]=110;m.c[i]=90;m.atr[i]=10;
 expect(fingerprint(m,i).dist_cloud_atr).toBe(-1);
});
test('zero-range bars match Python missing ADX and empty ATR percentile',()=>{
 const flat=seed.map(b=>({...b,open:100,high:100,low:100,close:100})),m=market(flat);
 expect(Number.isNaN(m.adx[600])).toBe(true);expect(fingerprint(m,600).atr_pct).toBe(.5);
});
