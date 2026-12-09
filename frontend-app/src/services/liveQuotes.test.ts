import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {getDualSnapshot,subscribeDual} from './quotes';
test('shared 1s poll goes browser-direct and a failed fetch preserves last-good timestamp without a tick',async()=>{
 const original=globalThis.fetch,urls:string[]=[];
 let fail=false;
 const ts=Date.now();
 globalThis.fetch=(async(input:RequestInfo|URL)=>{
  urls.push(String(input));if(fail)throw new Error('offline');
  if(String(input).includes('bitget.com'))return new Response(JSON.stringify({code:'00000',data:[]}));
  return new Response(JSON.stringify({price:3000.12,updatedAt:ts}),{status:200,headers:{'Content-Type':'application/json'}});
 }) as typeof fetch;
 const observations:{price:number|null;ts:number|null;status:string}[]=[];
 const stop=subscribeDual(()=>{const s=getDualSnapshot().spot;observations.push({price:s.price,ts:s.ts,status:s.status});});
 try{
  await new Promise(r=>setTimeout(r,30));
  assert.equal(getDualSnapshot().spot.price,3000.12);
  assert.equal(getDualSnapshot().spot.ts,ts);
  fail=true;await new Promise(r=>setTimeout(r,1050));
  assert.equal(getDualSnapshot().spot.price,3000.12);
  assert.equal(getDualSnapshot().spot.ts,ts);
  assert.equal(getDualSnapshot().spot.stale,true);
  assert.equal(getDualSnapshot().spot.status,'stale');
  assert.ok(urls.length>=2);assert.ok(urls.every(u=>u==='https://api.gold-api.com/price/XAU'||u.endsWith('/cfd/market/tickers')));
  assert.ok(observations.filter(o=>o.ts!==null).every(o=>o.ts===ts));
 }finally{stop();globalThis.fetch=original;}
});
