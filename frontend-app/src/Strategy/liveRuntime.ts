import { processDispatchTick, enableDispatchPersistence, resetDispatch, initializeDispatchHistory } from './dispatch/runtime';
import { isDispatchKey, moduleKey } from './dispatch/accounts';
import type { Bar } from '../chart/indicators';
import { getBitgetSnapshot, subscribeBitget, marketClosed } from '../services/bitget';
import { loadM5Seed } from '../services/chartHistory';
import { paperTrader } from './paperTrader';
import { signalBus } from './signalBus';
import {simJournal} from './simJournal';
import { atrValues, LIVE_STRATEGIES, strategySignals } from './spotStrategies';

export const SPOT_LABEL='Bitget CFD XAUUSD.s · 与 MT5/策略研究 App 同源';
export const BROKER_LABEL='Bitget CFD XAUUSD.s · PAPER/DRY_RUN';
export interface SpotBar extends Bar { provenance:'live'|'seed' }
/** Only accepted, monotonically newer source observations create bars. Missing
 * buckets are left missing: there is no timer, interpolation or invented OHLC. */
export class M5Bars {
 bars:SpotBar[]=[];
 private lastTs=0;
 seed(bars:Bar[]):void {if(!this.bars.length)this.bars=bars.slice(-499).map(b=>({...b,provenance:'seed'}));}
 tick(price:number,ts:number):{closed?:SpotBar;contiguous:boolean}|null {
  if(!Number.isFinite(price)||price<=0||!Number.isFinite(ts)||ts<=this.lastTs)return null;
  const time=Math.floor(ts/300000)*300;
  const tail=this.bars[this.bars.length-1];
  if(tail?.provenance==='live'&&time<Number(tail.time))return null;
  this.lastTs=ts;
  if(tail?.provenance==='live'&&Number(tail.time)===time){
   this.bars=[...this.bars.slice(0,-1),{...tail,high:Math.max(tail.high,price),low:Math.min(tail.low,price),close:price}];
   return {contiguous:true};
  }
  const closed=tail?.provenance==='live'?tail:undefined;
  this.bars=[...this.bars.filter(b=>Number(b.time)<time),{time,open:price,high:price,low:price,close:price,volume:0,provenance:'live' as const}].slice(-500);
  return {closed,contiguous:!!closed&&time===Number(closed.time)+300};
 }
}
export const liveBars=new M5Bars();
let snapshot={bars:[] as SpotBar[],seedLabel:'正在载入 Bitget 真实历史',status:'等待 Bitget CFD',lastTick:null as number|null,armed:false};
const listeners=new Set<()=>void>();
export const getLiveSnapshot=()=>snapshot;
export const subscribeLive=(fn:()=>void)=>{listeners.add(fn);return ()=>{listeners.delete(fn);};};
function publish(){snapshot={...snapshot,bars:[...liveBars.bars]};for(const fn of listeners)fn();}
let users=0,stop:(()=>void)|null=null,generation=0;
function close(key:string,price:number,reason:string){
 const p=paperTrader.getState().positions.find(p=>p.strategyKey===key);if(!p)return;
 const event={type:'CLOSE' as const,strategyKey:key,price,reason,confidence:1,suggestedSize:p.lot,ts:Date.now()};
 // Direct synchronous execution avoids SignalBus's cross-strategy arbitration.
 paperTrader.handleEvent(event); signalBus.emit(event);
}
function observe():void {
 const q=getBitgetSnapshot().quotes.find(item=>item.symbol==='XAUUSD.s');
 if(!canUseBitgetQuote(q)){snapshot={...snapshot,status:q?.status==='休市'?'休市':'STALE / Bitget CFD · 保留最后报价'};publish();return;}
 processSpotTick(q!.mid,q!.ts);
}
export function canUseBitgetQuote(q: {mid:number;ts:number;stale:boolean}|undefined, now=Date.now()): boolean {
 return !!q && Number.isFinite(q.mid) && q.mid>0 && Number.isFinite(q.ts) && q.ts<=now && now-q.ts<=10_000 && !q.stale && !marketClosed(q.ts);
}
/** Caller supplies validated, fresh spot observations; no networking or timers. */
export function processSpotTick(price:number,ts:number):void {
 const q={price,ts};
 const transition=liveBars.tick(q.price,q.ts);
 if(!transition)return;
 const closedBars=liveBars.bars.filter(b=>b!==liveBars.bars[liveBars.bars.length-1]);
 const atr=atrValues(closedBars).filter(Number.isFinite),current=atr[atr.length-1];
 const percentile=atr.length>=40?atr.filter(v=>v<=current).length/atr.length*100:null;
 paperTrader.markToMarket(q.price,percentile);
 processDispatchTick(q.price,q.ts);
 for(const p of paperTrader.getState().positions.filter(p=>!isDispatchKey(p.strategyKey))){
  const d=p.action==='buy'?1:-1;
  if(p.sl!==null&&d*(q.price-p.sl)<=0)close(p.strategyKey,q.price,'hard SL · observed spot / gap at actual quote');
  else if(p.tp!==null&&d*(q.price-p.tp)>=0)close(p.strategyKey,q.price,'TP · observed spot');
 }
 if(transition.closed){
  for(const strategy of LIVE_STRATEGIES){const signal=transition.contiguous?strategySignals(closedBars,strategy.key)[closedBars.length-1]:null;simJournal.evaluate(strategy.key,Number(transition.closed.time),q.ts,!transition.contiguous?'行情缺口 · 跳过入场':signal?`${signal.dir===1?'BUY':'SELL'} 候选 · 交由原风控核验`:'无信号 · 继续等待');}
  paperTrader.advanceClosedBar();
  const idx=closedBars.length-1;
  for(const p of paperTrader.getState().positions) if(typeof p.g2BarsLeft==='number'&&p.g2BarsLeft<=0) close(p.strategyKey,q.price,'G2 30-bar expiry · next available open');
  if(transition.contiguous){
   for(const strategy of LIVE_STRATEGIES){
    const pos=paperTrader.getState().positions.find(p=>p.magic===strategy.magic);
    const signal=strategySignals(closedBars,strategy.key)[idx];
    if(!signal)continue;
    if(pos){if((pos.action==='buy'?1:-1)!==signal.dir)close(strategy.key,q.price,'strategy opposite signal · next open');continue;}
    const event={type:signal.dir===1?'SIGNAL_LONG' as const:'SIGNAL_SHORT' as const,price:q.price,stopLoss:signal.stop,takeProfit:signal.tp,
     suggestedSize:signal.lot,strategyKey:strategy.key,confidence:signal.score/100,ts:q.ts,barTime:Number(transition.closed.time)*1000,
     reason:`${strategy.magic} ${strategy.name} ${signal.kind} · closed M5 → next open · ${SPOT_LABEL}`};
    const verdict=paperTrader.handleEvent(event);
    if(verdict.verdict==='pass'){
     if(signal.expiryBar!==undefined)paperTrader.setExpiry(strategy.key,signal.expiryBar-idx);
     const filled=paperTrader.getState().positions.find(p=>p.magic===strategy.magic);
     if(filled)signalBus.publishPaperFill({...event,paperFillTicket:filled.ticket});
    }
   }
  }else signalBus.log('feed-gap','Missing M5 buckets: no invented bars or delayed entry replay');
 }
 snapshot={...snapshot,status:'LIVE · Bitget CFD XAUUSD.s · SIM',lastTick:q.ts,armed:closedBars.length>=53};publish();
}
export function startLivePaper():()=>void {
 users++;
 if(users===1){const run=++generation;
  try{paperTrader.enablePersistence(localStorage);simJournal.enablePersistence(localStorage);enableDispatchPersistence(localStorage);}catch{signalBus.log('paper-storage','Storage unavailable; in-memory SIM');}
  void Promise.all([loadM5Seed(),initializeDispatchHistory()]).then(([seed])=>{if(run!==generation)return;liveBars.seed(seed.bars);snapshot={...snapshot,seedLabel:seed.label};publish();stop=subscribeBitget(observe);observe();});
 }
 return ()=>{users--;if(!users){generation++;stop?.();stop=null;}};
}
export function strategyStats(key:string){
 const state=paperTrader.getState(),row=Object.entries(state.strategyTotals??{}).filter(([k])=>moduleKey(k)===key).reduce((n,[,r])=>({pnl:n.pnl+r.pnl,wins:n.wins+r.wins,trades:n.trades+r.trades}),{pnl:0,wins:0,trades:0});
 const floating=state.positions.filter(p=>moduleKey(p.strategyKey)===key).reduce((n,p)=>n+p.profit,0);
 return {...row,floating,equity:500+row.pnl+floating,winRate:row.trades?row.wins/row.trades*100:null};
}
export function resetLivePaper(){paperTrader.reset();resetDispatch();}
