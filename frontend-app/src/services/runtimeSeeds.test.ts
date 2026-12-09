import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {loadM5Seed, loadH1Seed} from './chartHistory';
test('failed real M5 history yields no synthetic computation bars', async()=>{
 const original=globalThis.fetch;
 globalThis.fetch=(async()=>{throw new Error('offline');}) as typeof fetch;
 try {const result=await loadM5Seed();assert.equal(result.bars.length,0);assert.match(result.label,/stale/i);assert.match(result.label,/无行情|等待/);}finally{globalThis.fetch=original;}
});
test('failed H1 history explicitly labels bundled historical fallback and keeps original times', async()=>{
 const original=globalThis.fetch;
 globalThis.fetch=(async()=>{throw new Error('offline');}) as typeof fetch;
 try {const result=await loadH1Seed();assert.ok(result.bars.length>=120);assert.match(result.label,/stale/i);assert.match(result.label,/main_M5_H1/);assert.ok(Number(result.bars[result.bars.length-1]?.time)<Date.now()/1000);}finally{globalThis.fetch=original;}
});
