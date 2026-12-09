import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import {M5Bars} from './liveRuntime';
test('real ticks align UTC buckets, close once, skip gaps and reject repeated/stale ticks',()=>{
 const book=new M5Bars();
 assert.equal(book.tick(3001,600001)?.closed,undefined);
 assert.equal(book.tick(3002,600001),null);
 book.tick(3004,601000);
 const boundary=book.tick(3005,900001)!;
 assert.equal(boundary.closed?.time,600);
 assert.equal(boundary.closed?.high,3004);
 assert.equal(book.bars[book.bars.length-1]?.open,3005);
 const gap=book.tick(3010,1800001)!;
 assert.equal(gap.contiguous,false);
 assert.equal(book.bars.length,3);
 assert.equal(book.tick(3000,1600000),null);
});

test('Bitget simulation gate accepts only fresh source timestamps in open UTC sessions', async()=>{
 const {canUseBitgetQuote}=await import('./liveRuntime');
 const now=Date.parse('2026-12-09T13:00:00Z');
 const quote={mid:3771,ts:now-1000,stale:false};
 assert.equal(canUseBitgetQuote(quote,now),true);
 assert.equal(canUseBitgetQuote({...quote,ts:now-10001},now),false);
 assert.equal(canUseBitgetQuote({...quote,stale:true},now),false);
 assert.equal(canUseBitgetQuote(undefined,now),false);
 assert.equal(canUseBitgetQuote({...quote,ts:now+1000},now),false);
 const closed=Date.parse('2026-12-12T12:00:00Z');
 assert.equal(canUseBitgetQuote({...quote,ts:closed},closed),false);
});
