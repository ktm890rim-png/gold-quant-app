import {test,expect} from 'bun:test';
import {readFileSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {MARQUEE_LOOP_SECONDS} from '../src/pages/marketTape';
import {computeStrategyMarkers} from '../src/chart/strategyMarkers';
import {SimJournal} from '../src/Strategy/simJournal';
const fixtures=JSON.parse(gunzipSync(readFileSync(new URL('./fixtures/wlive-python-reference.json.gz',import.meta.url))).toString());
test('calm marquee loop is at least ninety seconds',()=>expect(MARQUEE_LOOP_SECONDS).toBeGreaterThanOrEqual(90));
test('chart markers match Python signal fixtures and exclude unclosed bars',()=>{
 for(const f of fixtures)for(const key of ['ultra_b','pro_dyn_g2_causal']){
 const markers=computeStrategyMarkers(f.bars,Infinity).filter(s=>s.strategyKey===key);
 expect(markers.map(s=>({time:s.time,side:s.side,price:s.price}))).toEqual(f.expected[key].map((s:any)=>({time:f.bars[s.idx].time,side:s.dir===1?'buy':'sell',price:f.bars[s.idx].close})));
 }
 const f=fixtures[0]; expect(computeStrategyMarkers(f.bars,Number(f.bars[0].time)+299)).toEqual([]);
});
test('closed-bar heartbeat is timestamped, deduplicated, bounded and persisted',()=>{
 const j=new SimJournal();const memory=new Map<string,string>();const storage={getItem:(k:string)=>memory.get(k)??null,setItem:(k:string,v:string)=>memory.set(k,v)};
 j.enablePersistence(storage);j.evaluate('ultra_b',600,900000,'no-signal');j.evaluate('ultra_b',600,900001,'no-signal');
 expect(j.getSnapshot().length).toBe(1);expect(j.getSnapshot()[0]).toMatchObject({barTime:600,ts:900000,message:'no-signal'});
 const restored=new SimJournal();restored.enablePersistence(storage);expect(restored.getSnapshot()).toEqual(j.getSnapshot());
 for(let i=1;i<310;i++)j.evaluate('ultra_b',600+i*300,900000+i*300000,'no-signal');expect(j.getSnapshot().length).toBe(300);
});

import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import SimStatus from '../src/components/SimStatus';
import {liveBars,processSpotTick} from '../src/Strategy/liveRuntime';
import {simJournal} from '../src/Strategy/simJournal';
test('module surface honestly shows four waiting engines, evaluation, balances and persistence',()=>{
 const html=renderToStaticMarkup(createElement(SimStatus));
 for(const text of ['52001','52002','52005','52006','等待信号','最近评估','收盘倒计时','余额','权益','前台推进','关页面暂停','状态'])expect(html).toContain(text);
});
test('runtime journals both M5 engines only after a live bar closes',()=>{
 const start=Date.parse('2030-01-08T12:00:00Z');
 liveBars.bars=[];const before=simJournal.getSnapshot().length;
 processSpotTick(4200,start);expect(simJournal.getSnapshot().length).toBe(before);
 processSpotTick(4201,start+300000);
 for(const key of ['ultra_b','pro_dyn_g2_causal'])expect(simJournal.getSnapshot().some(r=>r.key===key&&r.barTime===start/1000)).toBe(true);
});

import {h1Bars,processDispatchTick} from '../src/Strategy/dispatch/runtime';
test('each closed live H1 records dispatch and fixed evaluations without replaying seed bars',()=>{
 const start=Date.parse('2031-01-07T12:00:00Z');h1Bars.reset();
 processDispatchTick(4200,start);const before=simJournal.getSnapshot().length;
 processDispatchTick(4201,start+3600000);
 expect(simJournal.getSnapshot().length).toBe(before+2);
 for(const key of ['dispatch','fixed'])expect(simJournal.getSnapshot().find(r=>r.key===key&&r.barTime===start/1000)?.message).toContain('暖机');
});
test('journal reports storage failure without claiming saved state',()=>{
 const journal=new SimJournal();journal.enablePersistence({getItem:()=>null,setItem:()=>{throw new Error('quota');}});
 expect(journal.persistenceLabel).toContain('存储不可用');
});
