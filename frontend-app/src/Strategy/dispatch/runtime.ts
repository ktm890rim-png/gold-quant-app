import {simJournal} from '../simJournal';
import seed from './data/seed.json';
import { loadH1Seed } from '../../services/chartHistory';
import library from './data/experience.json';
import registry from './data/registry.json';
import { H1Bars, market, signals, fingerprint, decide, simulateSegment, advanceKillLatch, canResetKill, FEATURES, DECISION_CONFIG, type Segment, type HBar } from './engine';
import { paperTrader } from '../paperTrader';
import { signalBus } from '../signalBus';
import { isDispatchKey, moduleKey } from './accounts';
export {registry};
export const RESEARCH_VERSION='segment-censored-v3-base-20261209';
let seedLabel='bundled main_M5_H1 research seed · stale · 尚未抓取 Bitget',seedFetchedAt:number|null=null;
const STORAGE='gold-dispatch-bitget-v2';
export const h1Bars=new H1Bars();h1Bars.seed(seed);
interface Point {time:number;dispatch:number;fixed:number}
interface Controls {cooldown:number;losses:number;atr:number;peak:number;halved:boolean}
interface ResearchState {segmentStart:number;startedAt:number;fp:Record<string,number>;appended:Segment[];curve:Point[];killed:string;killAt:number;killTripAt:number|null;labelVersion:string;libraryVersion:string;configVersion:string;migrationPending?:boolean;controls:Record<string,Controls>;baseline:{dispatch:number;fixed:number}}
const fresh=():ResearchState=>({segmentStart:0,startedAt:0,fp:{},appended:[],curve:[],killed:'',killAt:0,killTripAt:null,labelVersion:RESEARCH_VERSION,libraryVersion:RESEARCH_VERSION,configVersion:RESEARCH_VERSION,controls:{},baseline:{dispatch:500,fixed:500}});
let state=fresh(),storage:Storage|null=null,lastTick=0,lastPersist=0;
const listeners=new Set<()=>void>();
function equity(key:string){const s=paperTrader.getState();return 500+Object.entries(s.strategyTotals??{}).filter(([k])=>moduleKey(k)===key).reduce((n,[,r])=>n+r.pnl,0)+s.positions.filter(p=>moduleKey(p.strategyKey)===key).reduce((n,p)=>n+p.profit,0);}
let snapshot=makeSnapshot();
function makeSnapshot(){const closed=h1Bars.bars.filter((b,i)=>b.provenance==='seed'||i<h1Bars.bars.length-1),window=closed.slice(-501),fp=closed.length>=120?fingerprint(market(closed),closed.length-1):{};
 const segmentStart=state.segmentStart||Math.floor(Date.now()/86400000)*86400;
 const decision=decide({start_time:new Date(segmentStart*1000).toISOString(),allfeats:Object.keys(state.fp).length?state.fp:fp},[...library.segments,...state.appended]);
 return {decision,fp:Object.keys(state.fp).length?state.fp:fp,segmentStart,segmentEnd:segmentStart+86400,startedAt:state.startedAt,lastTick,seedLabel,seedFetchedAt,seedEnd:(h1Bars.bars.filter(b=>b.provenance==='seed').slice(-1)[0]?.time??0)+3600,liveShare:window.length?window.filter(b=>b.provenance==='live').length/window.length:0,featureBars:window.length,bars:h1Bars.bars.length,appended:state.appended.length,curve:state.curve,killed:state.killed,killAt:state.killAt,killTripAt:state.killTripAt,migrationPending:!!state.migrationPending,labelVersion:state.labelVersion,resetEligible:canResetKill({reason:state.killed,trippedAt:state.killTripAt},state.curve.length-1,true),equity:{dispatch:equity('dispatch'),fixed:equity('fixed')},core:registry.core};
}
export const getDispatchSnapshot=()=>snapshot;
export const subscribeDispatch=(fn:()=>void)=>{listeners.add(fn);return ()=>{listeners.delete(fn);};};
function publish(persist=false){snapshot=makeSnapshot();if(persist)try{storage?.setItem(STORAGE,JSON.stringify({state,bars:h1Bars.bars,lastTick}));}catch{signalBus.log('dispatch-storage','Storage unavailable; dispatch remains in memory');}for(const fn of listeners)fn();}
export function enableDispatchPersistence(s:Storage){storage=s;try{const raw=JSON.parse(s.getItem(STORAGE)??s.getItem('gold-dispatch-v1')??'null');if(raw&&validResearch(raw.state)&&Array.isArray(raw.bars)&&raw.bars.length<=1500&&raw.bars.every(validBar)&&Number.isFinite(raw.lastTick)){state=raw.state;state.migrationPending=state.labelVersion!==RESEARCH_VERSION||state.configVersion!==RESEARCH_VERSION||state.libraryVersion!==RESEARCH_VERSION;
 state.fp=baseFeatures(state.fp);state.appended=state.appended.map(x=>({...x,allfeats:baseFeatures(x.allfeats)}));
 if(state.migrationPending&&state.killed&&state.killTripAt==null)state.killTripAt=Math.max(0,state.curve.length-1);
 h1Bars.reset();h1Bars.bars=raw.bars;lastTick=raw.lastTick;}}catch{signalBus.log('dispatch-storage','Invalid dispatch state discarded');}publish();}
function validBar(b:HBar){return ['seed','live'].includes(b.provenance)&&[b.time,b.open,b.high,b.low,b.close].every(Number.isFinite)&&b.time%3600===0&&b.low>0&&b.high>=Math.max(b.open,b.close)&&b.low<=Math.min(b.open,b.close);}
function baseFeatures(fp:Record<string,number>){return Object.fromEntries(FEATURES.filter(k=>Number.isFinite(fp[k])).map(k=>[k,fp[k]]));}
export async function initializeDispatchHistory(){const result=await loadH1Seed();seedLabel=result.label;seedFetchedAt=result.fetchedAt;const live=h1Bars.bars.filter(b=>b.provenance==='live'),first=live[0]?.time??Infinity;h1Bars.bars=[...result.bars.filter(b=>Number(b.time)<first).map(b=>({...b,time:Number(b.time),provenance:'seed'})),...live].slice(-1500);publish(true);}
function validResearch(s:ResearchState){return s&&Number.isFinite(s.segmentStart)&&s.segmentStart%86400===0&&Number.isFinite(s.startedAt)&&typeof s.killed==='string'&&Number.isInteger(s.killAt)&&s.killAt>=0&&s.killAt<=Math.max(0,s.curve?.length-1)&&(s.killTripAt==null?s.labelVersion!==RESEARCH_VERSION||!s.killed:Number.isInteger(s.killTripAt)&&!!s.killed&&s.killTripAt>=s.killAt&&s.killTripAt<=s.curve.length-1)&&s.controls&&typeof s.controls==='object'&&Object.values(s.controls).every(c=>[c.cooldown,c.losses,c.atr,c.peak].every(Number.isFinite)&&typeof c.halved==='boolean')&&library.features.every(k=>Number.isFinite(s.fp[k])||s.segmentStart===0)&&Array.isArray(s.curve)&&s.curve.every(p=>[p.time,p.dispatch,p.fixed].every(Number.isFinite))&&Array.isArray(s.appended)&&s.appended.every(x=>Date.parse(x.start_time)<Date.parse(x.end_time)&&library.features.every(k=>Number.isFinite(x.allfeats[k]))&&['trend','ichimoku','price_action','mean_reversion','breakout','smc','cash'].every(k=>Number.isFinite(x.pnl[k])));}
export function resetDispatch(){state=fresh();h1Bars.reset();h1Bars.seed(seed);lastTick=0;lastPersist=0;publish(true);}
export function resetKillSwitch(externalReviewAcknowledged=false){if(!canResetKill({reason:state.killed,trippedAt:state.killTripAt},state.curve.length-1,externalReviewAcknowledged)||state.migrationPending){signalBus.log('dispatch-kill-reset-refused','Explicit external review and >=30 new completed segments required');return false;}state.killed='';state.killTripAt=null;state.killAt=Math.max(0,state.curve.length-1);signalBus.log('dispatch-kill-reset','External/manual review acknowledged; 30-segment hold satisfied; new evaluation epoch');publish(true);return true;}
export function exportExperience(){return JSON.stringify({schema:'dispatch-local-v3',labelVersion:state.labelVersion,libraryVersion:state.libraryVersion,configVersion:state.configVersion,config:DECISION_CONFIG,configHash:RESEARCH_VERSION,segment_hours:24,features:FEATURES,seedLabel,seedFetchedAt,migrationPending:!!state.migrationPending,note:'Outcomes close at last in-segment H1 close; end_time is conservative actual boundary observation timestamp. Partial observed-hour coverage in source. Raw 0.02 lot units: $2/point; $0.96 round trip ($0.36 fee + $0.60 spread). Bitget CFD; no synthetic bars.',segments:state.appended},null,2);}
function close(key:string,price:number,ts:number,reason:string){const p=paperTrader.getState().positions.find(p=>p.strategyKey===key);if(!p)return;paperTrader.handleEvent({type:'CLOSE',strategyKey:key,price,ts,reason,confidence:1,suggestedSize:p.lot});const control=state.controls[key];if(control){const result=paperTrader.getState().closedTrades.slice(-1)[0];control.losses=result?.profit<0?control.losses+1:0;if(key.startsWith('fixed:')&&reason.includes('SL'))control.cooldown=ts+(key.endsWith('ma50')?12:6)*3600000;}publish(true);}
/** Quotes arrive from the shared Bitget CFD observer. */
export function processDispatchTick(price:number,ts:number){
 if(!Number.isFinite(ts)||ts<=lastTick)return;
 const transition=h1Bars.tick(price,ts);if(!transition)return;lastTick=ts;
 // Actual observed tick stops. No retrospective fill at an unobserved stop price.
 for(const p of paperTrader.getState().positions.filter(p=>isDispatchKey(p.strategyKey))){const d=p.action==='buy'?1:-1,ctl=state.controls[p.strategyKey];
  if(p.sl!==null&&d*(price-p.sl)<=0){close(p.strategyKey,price,ts,'H1 hard SL · actual observed quote/gap');continue;}
  if(ctl&&p.strategyKey.startsWith('fixed:')){
   if(p.strategyKey.endsWith('ma50')){ctl.peak=d===1?Math.max(ctl.peak,price):Math.min(ctl.peak,price);const trail=ctl.peak-d*3*ctl.atr,be=d*(price-p.entry_price)>=ctl.atr?p.entry_price:p.sl!;paperTrader.tightenStop(p.strategyKey,d===1?Math.max(p.sl!,trail,be):Math.min(p.sl!,trail,be));}
   if(p.strategyKey.endsWith('ts72')&&!ctl.halved&&d*(price-p.entry_price)<=-ctl.atr){ctl.halved=paperTrader.reducePosition(p.strategyKey,price,.5,'Round-3 TS adverse 1ATR half');if(ctl.halved)publish(true);}
  }
 }
 const nowSegment=Math.floor(ts/86400000)*86400,closed=h1Bars.bars.slice(0,-1);
 const boundary=state.segmentStart!==nowSegment;
 if(boundary){
  for(const p of paperTrader.getState().positions.filter(p=>isDispatchKey(p.strategyKey)))close(p.strategyKey,price,ts,'UTC segment boundary · next observed open');
  if(state.segmentStart&&!state.migrationPending){
   const start=closed.findIndex(b=>b.provenance==='live'&&b.time>=state.segmentStart),end=closed.length;
   if(start>=120&&end>start){const pnl=simulateSegment(closed,start,end,price),live=closed.slice(start,end);state.appended.push({source:`Bitget_CFD_UTC_boundary;label=segment-censored-v3-base-20261209;observed_hours=${live.length};partial=${state.startedAt>state.segmentStart*1000||live.length!==24}`,start_time:new Date(state.segmentStart*1000).toISOString(),end_time:new Date(ts).toISOString(),allfeats:state.fp,pnl});signalBus.log('dispatch-writeback',`Segment ${state.segmentStart}: all 7 playbooks, ${live.length} observed H1; no gap interpolation`);}
   state.curve=[...state.curve,{time:Math.floor(ts/1000),dispatch:equity('dispatch'),fixed:equity('fixed')}];
   const next=advanceKillLatch({reason:state.killed,trippedAt:state.killTripAt===null?null:state.killTripAt-state.killAt},state.curve.slice(state.killAt));if(next.reason&&!state.killed){state.killed=next.reason;state.killTripAt=state.killAt+next.trippedAt!;signalBus.log('dispatch-kill',`${next.reason}; dispatch new entries disabled, exits continue, fixed continues`);}
  }
  if(state.migrationPending){state.appended=[];state.curve=[];state.fp={};state.killAt=0;state.killTripAt=state.killed?0:null;state.labelVersion=state.libraryVersion=state.configVersion=RESEARCH_VERSION;state.migrationPending=false;signalBus.log('dispatch-migration','New v3 research epoch at completed boundary; paper balances/positions/stops/controls/latch preserved');}
  state.segmentStart=nowSegment;state.startedAt=ts;state.fp=closed.length>=120?fingerprint(market(closed),closed.length-1):{};
  if(!state.curve.length)state.curve=[{time:Math.floor(ts/1000),dispatch:equity('dispatch'),fixed:equity('fixed')}];
  signalBus.log('dispatch-segment',`${new Date(nowSegment*1000).toISOString()} UTC · ${decide({start_time:new Date(nowSegment*1000).toISOString(),allfeats:state.fp},[...library.segments,...state.appended]).choice.join('+')}`);
 }
 if(transition.closed)for(const key of ['dispatch','fixed'])simJournal.evaluate(key,transition.closed.time,ts,!transition.contiguous?'H1 行情缺口 · 跳过入场':closed.length<120?'H1 暖机 · 等待历史':'H1 已闭合 · 评估信号与原风控');
 // Require contiguous live H1 confirmation. Never execute seed or stale gap signals.
 if(transition.closed&&transition.contiguous&&closed.length>=120){
  const m=market(closed),sigs=signals(m),i=closed.length-1,a=m.atr[i],fp=fingerprint(m,i),selection=decide({start_time:new Date(state.segmentStart*1000).toISOString(),allfeats:state.fp},[...library.segments,...state.appended]).choice;
  const allocations:Record<string,number>={'fixed:ma50':.01,'fixed:ts72':.01};
  for(const pb of selection){if(pb==='cash')continue;const lot=.02/selection.length;if(pb==='trend'){allocations['dispatch:ma50']=lot/2;allocations['dispatch:ts72']=lot/2;}else allocations[`dispatch:${pb}`]=lot;}
  const fixedRaw=(leg:string)=>{const key=`fixed:${leg}`,pnl=paperTrader.getState().strategyTotals?.[key]?.pnl??0,ctl=state.controls[key];let size=.01;if(leg==='ma50'&&pnl<75)size*=.5;if(leg==='ts72'){size*=Math.max(.25,Math.min(1,10/a));if(pnl<0)size*=.5;if((ctl?.losses??0)>=3)size*=.5;}return size;};
  const rawMa=fixedRaw('ma50'),rawTs=fixedRaw('ts72');
  allocations['fixed:ma50']=Math.max(.005,Math.min(.015,.02*rawMa/(rawMa+rawTs)));allocations['fixed:ts72']=.02-allocations['fixed:ma50'];
  for(const [key,lot] of Object.entries(allocations)){
   const leg=key.split(':')[1],target=sigs[leg][i],p=paperTrader.getState().positions.find(p=>p.strategyKey===key);
   if(p&&(target===0||target!==(p.action==='buy'?1:-1)))close(key,price,ts,'H1 playbook flat/flip · closed bar → next open');
   if(!target||paperTrader.getState().positions.some(p=>p.strategyKey===key)||key.startsWith('dispatch:')&&(state.killed||state.migrationPending))continue;
   const ctl=state.controls[key]??{cooldown:0,losses:0,atr:a,peak:price,halved:false};if(ts<ctl.cooldown)continue;
   const size=lot; // normalized equal module budget; adaptive fixed weights computed above.
   const event={type:target===1?'SIGNAL_LONG' as const:'SIGNAL_SHORT' as const,strategyKey:key,price,ts,barTime:transition.closed.time*1000,stopLoss:price-target*2*a,suggestedSize:size,h1AtrPercentile:fp.atr_pct*100,confidence:1,reason:`${key.startsWith('dispatch:')?52005:52006} ${key} · 2ATR hard SL · H1 closed → next observed open · Bitget CFD / PAPER`};
   const verdict=paperTrader.handleEvent(event);if(verdict.verdict==='pass')state.controls[key]={...ctl,atr:a,peak:price,halved:false};
  }
 }
 const persist=!!transition.closed||boundary||ts-lastPersist>=60000;if(persist)lastPersist=ts;publish(persist);
}
