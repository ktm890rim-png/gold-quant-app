import {expect,test} from 'bun:test';
import fixtures from './fixtures/dispatch-parity.json';
import library from '../src/Strategy/dispatch/data/experience.json';
import {decide, H1Bars, market, fingerprint, simulateSegment} from '../src/Strategy/dispatch/engine';
import seed from '../src/Strategy/dispatch/data/seed.json';
test('Python v3 base Top2 v1 cash and 20% prior parity (566 fixtures, including tied distances)',()=>{for(const f of fixtures){const d=decide(f.target,f.pool??library.segments,f.features);expect(d.choice).toEqual(f.choice);expect(d.flat).toBe(f.flat);for(const p of ['trend','ichimoku','price_action'])expect(d.scores[p]).toBeCloseTo(f.scores[p as keyof typeof f.scores],9);}});
test('H1 monotonic observations, UTC buckets; no gap bars',()=>{const b=new H1Bars();expect(b.tick(3000,3600000)).toBeTruthy();expect(b.tick(1,3600000)).toBeNull();b.tick(3010,3601000);const t=b.tick(3020,10800000);expect(t?.contiguous).toBe(false);expect(b.bars.map(x=>x.time)).toEqual([3600,10800]);expect(b.bars[0].high).toBe(3010);});
test('library time embargo',()=>{const target={...library.segments[0],start_time:'2020-01-01T00:00:00Z'};expect(decide(target,library.segments).choice).toEqual(['cash']);expect(decide(target,library.segments).poolSize).toBe(0);});
test('real seed features and all counterfactual outcomes finite',()=>{const f=fingerprint(market(seed),600);expect(Object.values(f).every(Number.isFinite)).toBe(true);const out=simulateSegment(seed,600,624,seed[624].open);expect(Object.keys(out).sort()).toEqual(['breakout','cash','ichimoku','mean_reversion','price_action','smc','trend']);expect(Object.values(out).every(Number.isFinite)).toBe(true);});


import marketRefs from './fixtures/dispatch-market-parity.json';
import {signals} from '../src/Strategy/dispatch/engine';
test('real H1 market fingerprint and playbook signals match Python',()=>{const m=market(seed),sig=signals(m);for(const ref of marketRefs){const fp=fingerprint(m,ref.i);for(const k of library.features)expect(fp[k]).toBeCloseTo((ref.fp as Record<string,number>)[k],3);for(const [k,v] of Object.entries(ref.signals))expect(sig[k][ref.i]).toBe(v);}});

import {PaperTrader} from '../src/Strategy/paperTrader';
import {RiskEngine} from '../src/Risk/riskEngine';
import {SignalBus} from '../src/Strategy/signalBus';
import {processDispatchTick,resetDispatch,getDispatchSnapshot,exportExperience,enableDispatchPersistence} from '../src/Strategy/dispatch/runtime';
import {paperTrader} from '../src/Strategy/paperTrader';
const storageFixture=()=>{const data=new Map<string,string>();return {getItem:(k:string)=>data.get(k)??null,setItem:(k:string,v:string)=>data.set(k,v)} as Storage;};
test('new magic fractional fills, mandatory SL and isolated legacy daily latch; reset $2000',()=>{
 const bus=new SignalBus(),risk=new RiskEngine({},bus),trader=new PaperTrader(risk,bus,2000,Date.now,false);
 const e={type:'SIGNAL_LONG' as const,price:3000,ts:Date.now(),confidence:1,suggestedSize:.005,strategyKey:'dispatch:ma50',reason:'test',stopLoss:2980,h1AtrPercentile:50};
 try{trader.markToMarket(3000,50);expect(trader.handleEvent({...e,stopLoss:undefined}).verdict).toBe('veto');expect(trader.handleEvent(e).verdict).toBe('pass');expect(trader.getState().positions[0].magic).toBe(52005);expect(trader.handleEvent({...e,strategyKey:'fixed:ma50'}).verdict).toBe('pass');expect(trader.handleEvent({...e,strategyKey:'ultra_b',suggestedSize:.02,takeProfit:3100}).verdict).toBe('pass');
 trader.markToMarket(2984,50);trader.markToMarket(3000,50);
 expect(trader.handleEvent({...e,strategyKey:'pro_dyn_g2_causal',suggestedSize:.02,takeProfit:3100}).verdict).toBe('veto');
 expect(trader.handleEvent({...e,strategyKey:'fixed:ts72'}).verdict).toBe('pass');
 const store=storageFixture();trader.enablePersistence(store);const restored=new PaperTrader(risk,new SignalBus(),2000,Date.now,false);restored.enablePersistence(store);expect(restored.getState().positions.map(p=>p.magic)).toContain(52005);expect(restored.getState().positions.map(p=>p.magic)).toContain(52006);restored.reset();expect(restored.getState().account.equity).toBe(2000);restored.dispose();
 }finally{trader.dispose();risk.dispose();bus.dispose();}
});
test('UTC runtime rolls observed H1, writes all outcomes only for future, persists state; no seed trades',()=>{
 resetDispatch();paperTrader.reset();const store=storageFixture();enableDispatchPersistence(store);
 const start=Date.parse('2026-12-10T00:00:00Z');
 processDispatchTick(3600,start);expect(paperTrader.getState().positions).toHaveLength(0);
 for(let h=1;h<=24;h++){paperTrader.markToMarket(3600+h,50);processDispatchTick(3600+h,start+h*3600000);}
 const s=getDispatchSnapshot();expect(s.appended).toBe(1);expect(s.segmentStart).toBe(start/1000+86400);const exported=JSON.parse(exportExperience());expect(exported.segments[0].source).toContain('observed_hours=24');expect(exported.segments[0].end_time).toBe('2026-12-11T00:00:00.000Z');expect(Object.keys(exported.segments[0].pnl)).toHaveLength(7);expect(s.decision.poolSize).toBe(592);expect(s.liveShare).toBeGreaterThan(0);
 const before=JSON.stringify(s.fp);enableDispatchPersistence(store);expect(JSON.stringify(getDispatchSnapshot().fp)).toBe(before);
 resetDispatch();paperTrader.reset();
},30000);

test('one-time $1000 v1 pair migration preserves positions, PnL and daily breaker, adds only new balances',()=>{const store=storageFixture(),bus=new SignalBus(),risk=new RiskEngine({},bus),old=new PaperTrader(risk,bus,1000,Date.now,false);old.markToMarket(3000,50);old.handleEvent({type:'SIGNAL_LONG',strategyKey:'ultra_b',ts:Date.now(),price:3000,stopLoss:2900,takeProfit:3100,suggestedSize:.02,confidence:1,reason:'legacy'});old.markToMarket(2980,50);old.markToMarket(3000,50);store.setItem('gold-live-paper-v1',JSON.stringify(old.getState()));const next=new PaperTrader(risk,new SignalBus(),2000,Date.now,false);next.enablePersistence(store);expect(next.getState().positions[0].magic).toBe(52001);expect(next.getState().account.balance).toBe(2000);expect(next.getState().scopedRisk?.legacy.dailyHalted).toBe(true);expect(next.getState().scopedRisk?.dispatch.dayStartEquity).toBe(500);old.dispose();next.dispose();risk.dispose();bus.dispose();});
