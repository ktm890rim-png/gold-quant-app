/** Shared public market data. Bitget CFD is the primary broker feed; gold-api.com remains a spot reference only. */
import {getBitgetSnapshot, subscribeBitget, BITGET_LABEL, type CFDQuote} from './bitget';
export type QuoteSource='live';
export interface Quote {readonly symbol:string;readonly bid:number;readonly ask:number;readonly mid:number;readonly change_pct:number;readonly ts:number;readonly source:QuoteSource;readonly stale:boolean;readonly status:string;readonly spread:number}
export type QuoteSnapshot=readonly Quote[];export type QuoteListener=(quotes:QuoteSnapshot)=>void;
export const STALE_AFTER_MS=10_000;
export function priceDigits(symbol:string):number{const s=symbol.replace(/[^a-z]/gi,'').toUpperCase();if(/^XAU|^XAG/.test(s))return 2;if(s.includes('JPY'))return 3;return /^[A-Z]{6}$/.test(s)?5:2;}
export function formatPrice(symbol:string,price:number):string{if(!Number.isFinite(price))return '—';return price.toLocaleString('en-US',{minimumFractionDigits:priceDigits(symbol),maximumFractionDigits:priceDigits(symbol)});}
function mapQuote(q:CFDQuote):Quote{return {...q,source:'live' as const};}
export function isQuoteStale(q:Quote,now=Date.now()):boolean{return q.stale||now-q.ts>STALE_AFTER_MS;}
let quotes:QuoteSnapshot=[];const listeners=new Set<QuoteListener>();let stopBitget:(()=>void)|null=null;
export function getQuotes():QuoteSnapshot{return quotes;}
export function subscribe(listener:QuoteListener):()=>void{listeners.add(listener);if(listeners.size===1)stopBitget=subscribeBitget(()=>{quotes=getBitgetSnapshot().quotes.map(mapQuote);const fresh=getQuotes();for(const fn of listeners)try{fn(fresh)}catch{/* isolate UI listeners */}});listener(getQuotes());return()=>{listeners.delete(listener);if(!listeners.size){stopBitget?.();stopBitget=null;}};}
export const quoteService=Object.freeze({subscribe,getQuotes});export default quoteService;

export type PrimarySource='spot'|'broker';export type DualQuoteStatus='live'|'demo'|'disconnected'|'delayed'|'stale'|'closed';
export interface SpotQuote {readonly price:number|null;readonly ts:number|null;readonly stale:boolean;readonly status:DualQuoteStatus;readonly transport:'backend'|'direct'}
export interface BrokerQuote {readonly label:string;readonly bid:number|null;readonly ask:number|null;readonly spread:number|null;readonly ts:number|null;readonly stale:boolean;readonly status:DualQuoteStatus}
export interface DualQuoteSnapshot {readonly spot:SpotQuote;readonly broker:BrokerQuote;readonly primarySource:PrimarySource}
const disconnectedSpot:SpotQuote={price:null,ts:null,stale:true,status:'disconnected',transport:'direct'};
const disconnectedBroker:BrokerQuote={label:`${BITGET_LABEL} · 无行情`,bid:null,ask:null,spread:null,ts:null,stale:true,status:'disconnected'};
let dualSnapshot:DualQuoteSnapshot={spot:disconnectedSpot,broker:disconnectedBroker,primarySource:'broker'};
const dualListeners=new Set<()=>void>();let dualStop:(()=>void)|null=null;let spotTimer:ReturnType<typeof setTimeout>|null=null;let spotAbort:AbortController|null=null;
function publishDual(){for(const f of dualListeners)try{f()}catch{/* isolate UI listeners */}}
function statusFor(q:CFDQuote|undefined):DualQuoteStatus{if(!q)return 'disconnected';if(q.status==='休市')return 'closed';if(q.status==='延迟')return 'delayed';if(q.status==='stale')return 'stale';return 'live';}
function updateBitget(){const q=getBitgetSnapshot().quotes.find(x=>x.symbol==='XAUUSD.s');const status=statusFor(q);dualSnapshot={...dualSnapshot,broker:q?{label:BITGET_LABEL,bid:q.bid,ask:q.ask,spread:q.spread,ts:q.ts,stale:q.stale,status}:disconnectedBroker};publishDual();}
async function fetchSpot(){if(typeof document!=='undefined'&&document.hidden)return;const c=new AbortController();spotAbort?.abort();spotAbort=c;try{const r=await fetch('https://api.gold-api.com/price/XAU',{signal:c.signal,cache:'no-store'});if(!r.ok)throw new Error('spot HTTP');const v=await r.json() as Record<string,unknown>;const price=Number(v.price),raw=v.updatedAt??v.timestamp??v.ts;const ts=typeof raw==='number'?raw:typeof raw==='string'?(Number.isFinite(Number(raw))?Number(raw):Date.parse(raw)):NaN;if(!Number.isFinite(price)||price<=0||!Number.isFinite(ts))throw new Error('spot payload');dualSnapshot={...dualSnapshot,spot:{price,ts:ts<1e12?ts*1000:ts,stale:false,status:'live',transport:'direct'}};publishDual();}catch{if(!c.signal.aborted)dualSnapshot={...dualSnapshot,spot:{...dualSnapshot.spot,stale:true,status:dualSnapshot.spot.ts===null?'disconnected':'stale'}};publishDual();}finally{spotAbort=null;spotTimer=dualListeners.size?setTimeout(()=>void fetchSpot(),1000):null;}}
export function getDualSnapshot():DualQuoteSnapshot{return dualSnapshot}
export function setPrimarySource(primarySource:PrimarySource):void{if(primarySource!==dualSnapshot.primarySource){dualSnapshot={...dualSnapshot,primarySource};publishDual();}}
export function getPrimaryPrice(s:DualQuoteSnapshot):number|null{const q=s.primarySource==='broker'?s.broker:s.spot;return q.status==='disconnected'||q.stale?null:s.primarySource==='broker'?s.broker.bid!==null&&s.broker.ask!==null?(s.broker.bid+s.broker.ask)/2:null:s.spot.price;}
export function subscribeDual(listener:()=>void):()=>void{dualListeners.add(listener);if(dualListeners.size===1){dualStop=subscribeBitget(updateBitget);void fetchSpot();if(typeof document!=='undefined')document.addEventListener('visibilitychange',updateBitget);}listener();return()=>{dualListeners.delete(listener);if(!dualListeners.size){dualStop?.();dualStop=null;if(spotTimer)clearTimeout(spotTimer);spotTimer=null;spotAbort?.abort();if(typeof document!=='undefined')document.removeEventListener('visibilitychange',updateBitget);}};}
export const fetchDualQuotes=async()=>({spot:dualSnapshot.spot,broker:dualSnapshot.broker});
