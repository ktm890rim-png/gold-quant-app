import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { PaperTrader } from './paperTrader';
import { RiskEngine } from '../Risk/riskEngine';
import { SignalBus } from './signalBus';
const event = { type: 'SIGNAL_LONG' as const, strategyKey: 'ultra_b', ts: Date.now(), price: 3000, stopLoss: 2990, takeProfit: 3020, confidence: .9, suggestedSize: .02, reason: 'test' };
test('paper requires TP, isolates one position per strategy and preserves magic', () => {
 const bus = new SignalBus(), risk = new RiskEngine({}, bus), trader = new PaperTrader(risk, bus, 1000);
 trader.markToMarket(3000, 50);
 assert.equal(trader.handleEvent({...event, takeProfit: undefined}).verdict, 'veto');
 assert.equal(trader.handleEvent(event).verdict, 'pass');
 assert.equal(trader.getState().positions[0].magic, 52001);
 assert.equal(trader.handleEvent(event).verdict, 'veto');
 trader.dispose(); risk.dispose(); bus.dispose();
});
test('daily loss is a fixed $30 and stays halted after recovery', () => {
 const bus = new SignalBus(), risk = new RiskEngine({}, bus), trader = new PaperTrader(risk, bus, 1000);
 trader.markToMarket(3000, 50); trader.handleEvent(event);
 trader.markToMarket(2984, 50); trader.markToMarket(3000, 50);
 assert.equal(trader.handleEvent({...event, strategyKey: 'pro_dyn_g2_causal'}).verdict, 'veto');
 trader.dispose(); risk.dispose(); bus.dispose();
});
test('persistent SIM restores positions, magic and sub-equity, and reset clears saved exposure', () => {
 const data=new Map<string,string>();
 const storage={getItem:(k:string)=>data.get(k)??null,setItem:(k:string,v:string)=>{data.set(k,v);}} as Storage;
 const bus=new SignalBus(),risk=new RiskEngine({},bus),trader=new PaperTrader(risk,bus,1000);
 trader.enablePersistence(storage);trader.markToMarket(3000,50);trader.handleEvent(event);
 const restored=new PaperTrader(risk,new SignalBus(),1000);
 restored.enablePersistence(storage);
 assert.equal(restored.getState().positions[0].magic,52001);
 assert.equal(restored.getState().account.balance,1000);
 restored.reset();
 assert.equal(restored.getState().positions.length,0);
 assert.equal(JSON.parse(storage.getItem('gold-live-paper-v2')!).account.equity,1000);
 trader.dispose();restored.dispose();risk.dispose();bus.dispose();
});
test('UTC midnight clears daily halt; live order lots clamp to 0.01..0.03 and protection still gates',()=>{
 let now=Date.UTC(2026,11,7,23,59);
 const bus=new SignalBus(),risk=new RiskEngine({},bus,()=>now),trader=new PaperTrader(risk,bus,1000,()=>now);
 trader.markToMarket(3000,50);trader.handleEvent({...event,suggestedSize:1});
 assert.equal(trader.getState().positions[0].lot,.03);
 trader.markToMarket(2989,50);
 trader.handleEvent({...event,type:'CLOSE',price:2989});
 assert.equal(trader.getState().dailyHalted,true);
 now+=120000;trader.markToMarket(3000,50);
 assert.equal(trader.getState().dailyHalted,false);
 assert.equal(trader.handleEvent({...event,ts:now,suggestedSize:0}).verdict,'pass');
 assert.equal(trader.getState().positions[0].lot,.01);
 risk.setEmergencyStopped(true);
 assert.equal(trader.handleEvent({...event,type:'CLOSE',price:2990}).verdict,'pass');
 trader.dispose();risk.dispose();bus.dispose();
});
test('three small losses halt entries only until the next UTC day',()=>{
 let now=Date.UTC(2026,11,7,12);
 const bus=new SignalBus(),risk=new RiskEngine({},bus,()=>now),trader=new PaperTrader(risk,bus,1000,()=>now);
 for(let i=0;i<3;i++){
  trader.markToMarket(3000,50);
  assert.equal(trader.handleEvent({...event,ts:now,suggestedSize:.01}).verdict,'pass');
  trader.handleEvent({...event,ts:now,type:'CLOSE',price:2998});
 }
 assert.equal(trader.handleEvent(event).verdict,'veto');
 now+=86400000;trader.markToMarket(3000,50);
 assert.equal(trader.handleEvent({...event,ts:now}).verdict,'pass');
 trader.dispose();risk.dispose();bus.dispose();
});
