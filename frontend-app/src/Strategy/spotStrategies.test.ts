import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { strategySignals, tGateBlocked } from './spotStrategies';
test('UTC T-Gate endpoints and score exception are exact', () => {
 const at=(h:number,m:number)=>Date.UTC(2026,11,7,h,m)/1000;
 assert.equal(tGateBlocked(at(12,25),95),true);
 assert.equal(tGateBlocked(at(12,30),70),false);
 assert.equal(tGateBlocked(at(19,55),85),true);
 assert.equal(tGateBlocked(at(19,55),95),false);
});
test('warmup and flat market never fabricate entries', () => {
 const bars=Array.from({length:500},(_,i)=>({time:1800000000+i*300,open:3000,high:3000,low:3000,close:3000,volume:0}));
 for(const key of ['ultra_b','pro_dyn_g2_causal'] as const) {
  assert.equal(strategySignals(bars,key).filter(Boolean).length,0);
  assert.deepEqual(strategySignals(bars.slice(0,5),key),Array(5).fill(null));
 }
});
