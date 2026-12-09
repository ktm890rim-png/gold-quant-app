import {test,expect} from 'bun:test';
import {readFileSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import type {Bar} from '../src/chart/indicators';
interface Expected {idx:number;dir:number;stop:number;tp:number;lot:number;kind:string}
const reference=JSON.parse(gunzipSync(readFileSync(new URL('./fixtures/wlive-python-reference.json.gz',import.meta.url))).toString()) as {bars:Bar[];expected:Record<StrategyKey,Expected[]>}[];
import {strategySignals, type StrategyKey} from '../src/Strategy/spotStrategies';
import {getLiveSnapshot,liveBars,processSpotTick} from '../src/Strategy/liveRuntime';
import {paperTrader} from '../src/Strategy/paperTrader';
test('TS matches 72 Python signals incl. 14 causal G2 over 24 different 500-bar fixtures',()=>{
 let count=0;
 for(const f of reference)for(const key of ['ultra_b','pro_dyn_g2_causal'] as StrategyKey[]) {
  const actual=strategySignals(f.bars,key).flatMap((s,idx)=>s?[{idx,dir:s.dir,stop:s.stop,tp:s.tp,lot:s.lot,kind:s.kind}]:[]);
  expect(actual).toEqual(f.expected[key]);count+=actual.length;
 }
 expect(count).toBe(72);
});
test('PRO causal prefix remains identical after future bars arrive',()=>{
 for(const f of reference.slice(0,4)) {
  const full=strategySignals(f.bars,'pro_dyn_g2_causal');
  for(let n=100;n<=500;n+=50)expect(strategySignals(f.bars.slice(0,n),'pro_dyn_g2_causal')).toEqual(full.slice(0,n));
 }
});
test('runtime waits for closed M5 and fills at next open, then marks/exits at actual live spot',()=>{
 const f=reference.find(f=>f.expected.ultra_b.some(s=>s.kind==='base'))!;
 const signal=f.expected.ultra_b.find(s=>s.kind==='base')!;
 // Last bar of seed is replaced by real observations, never executed retroactively.
 liveBars.seed(f.bars.slice(0,signal.idx));
 const b=f.bars[signal.idx],ts=Number(b.time)*1000;
 paperTrader.reset();
 processSpotTick(b.open,ts+1);
 processSpotTick(b.low,ts+2);
 processSpotTick(b.high,ts+3);
 processSpotTick(b.close,ts+4);
 expect(paperTrader.getState().positions.length).toBe(0);
 const fill=b.close;
 processSpotTick(fill,ts+300001);
 const state=paperTrader.getState(),p=state.positions.find(p=>p.magic===52001);
 expect(p).toBeDefined();expect(p!.entry_price).toBe(fill);
 expect(state.positions.map(p=>p.magic).sort()).toEqual([52001,52002]);
 expect(p!.sl).toBeCloseTo(signal.stop,10);expect(p!.tp).toBeCloseTo(signal.tp,10);
 expect(p!.lot).toBe(signal.lot);
 expect(getLiveSnapshot().bars[getLiveSnapshot().bars.length-1].provenance).toBe('live');
 paperTrader.setExpiry('pro_dyn_g2_causal',1);
 processSpotTick(fill,ts+900001); // gap: expiry must run while fresh entries are suppressed
 expect(paperTrader.getState().positions.some(p=>p.magic===52002)).toBe(false);
 expect(paperTrader.getState().closedTrades.find(p=>p.magic===52002)?.exitReason).toContain('expiry');
 processSpotTick(signal.stop-signal.dir,ts+901000);
 expect(paperTrader.getState().positions.find(p=>p.magic===52001)).toBeUndefined();
 expect(paperTrader.getState().closedTrades.find(p=>p.magic===52001)?.exit_price).toBe(signal.stop-signal.dir);
 paperTrader.reset();
});
