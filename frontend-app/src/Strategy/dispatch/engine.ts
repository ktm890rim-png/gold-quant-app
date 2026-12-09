import library from './data/experience.json';
export interface HBar {time:number;open:number;high:number;low:number;close:number;volume:number;provenance:string}
export interface Segment {source:string;start_time:string;end_time:string;allfeats:Record<string,number>;pnl:Record<string,number>}
export const VERIFIED=['trend','ichimoku','price_action'];
export const FEATURES=library.features;
export const DECISION_CONFIG=Object.freeze({k:10,shrink:.2,cash:'v1',topn:2,status:'provisional research baseline'});
export const PLAYBOOKS=['trend','ichimoku','price_action','mean_reversion','breakout','smc','cash'];
export class H1Bars {
 bars:HBar[]=[];private last=0;
 reset(){this.bars=[];this.last=0;}
 seed(bars:HBar[]){if(!this.bars.length)this.bars=bars.map(b=>({...b,provenance:'seed'}));}
 tick(price:number,ts:number):{closed?:HBar;contiguous:boolean}|null{
  if(!Number.isFinite(price)||price<=0||!Number.isFinite(ts)||ts<=this.last)return null;
  const time=Math.floor(ts/3600000)*3600,tail=this.bars[this.bars.length-1];
  if(tail&&time<tail.time)return null;this.last=ts;
  if(tail?.provenance==='live'&&tail.time===time){this.bars=[...this.bars.slice(0,-1),{...tail,high:Math.max(tail.high,price),low:Math.min(tail.low,price),close:price}];return {contiguous:true};}
  this.bars=[...this.bars.filter(b=>b.time<time),{time,open:price,high:price,low:price,close:price,volume:0,provenance:'live'}].slice(-1500);
  return {closed:tail?.provenance==='live'?tail:undefined,contiguous:tail?.provenance==='live'&&time===tail.time+3600};
 }
}
export function decide(target:Pick<Segment,'start_time'|'allfeats'>,pool:Segment[]=library.segments,features=FEATURES){
 const lib=pool.filter(s=>Date.parse(s.end_time)<=Date.parse(target.start_time)).sort((a,b)=>Date.parse(a.end_time)-Date.parse(b.end_time));
 if(lib.length<30)return {choice:['cash'],flat:true,scores:{} as Record<string,number>,bestScore:0,consensus:0,neighbors:[] as {segment:Segment;distance:number;similarity:number}[],poolSize:lib.length,reason:'Insufficient history (<30)'};
 const sd=features.map(f=>{const mu=lib.reduce((n,s)=>n+s.allfeats[f],0)/lib.length;return Math.sqrt(lib.reduce((n,s)=>n+(s.allfeats[f]-mu)**2,0)/lib.length)||1;});
 const neighbors=lib.map(segment=>{const distance=Math.sqrt(features.reduce((n,f,i)=>n+((segment.allfeats[f]-target.allfeats[f])/sd[i])**2,0));return {segment,distance,similarity:1/(1+distance)};}).sort((a,b)=>a.distance-b.distance).slice(0,10);
 const den=neighbors.reduce((n,x)=>n+x.similarity,0),scores:Record<string,number>={};
 VERIFIED.forEach(p=>{const raw=neighbors.reduce((n,x)=>n+x.similarity*x.segment.pnl[p],0)/den,prior=lib.reduce((n,s)=>n+s.pnl[p],0)/lib.length;scores[p]=.8*raw+.2*prior;});
 const ranked=[...VERIFIED].sort((a,b)=>scores[b]-scores[a]),bestScore=scores[ranked[0]];
 const consensus=neighbors.filter(x=>VERIFIED.every(p=>x.segment.pnl[p]<=0)).length/neighbors.length,flat=bestScore<=0;
 const choice=flat?['cash']:ranked.slice(0,2);
 return {choice,flat,scores,bestScore,consensus,neighbors,poolSize:lib.length,reason:flat?'Provisional research baseline: v1 cash (best score <=0)':'Provisional research baseline: v3 base K10 Top2, 20% prior shrinkage; no superiority claim'};
}
const avg=(x:number[])=>x.reduce((a,b)=>a+b,0)/x.length;
const sign=(x:number)=>x>0?1:x<0?-1:0;
const round=(x:number,d=3)=>Number(x.toFixed(d));
export function market(bars:HBar[]){
 const c=bars.map(b=>b.close),n=c.length,atr:number[]=[],ma:number[]=[],rsi:number[]=[],adx:number[]=[],ten:number[]=[],kij:number[]=[],sa:number[]=[],sb:number[]=[],dx:number[]=[],tr:number[]=[],pdm:number[]=[],mdm:number[]=[];
 const high=(s:number,e:number)=>Math.max(...bars.slice(s,e).map(b=>b.high));const low=(s:number,e:number)=>Math.min(...bars.slice(s,e).map(b=>b.low));
 for(let i=0;i<n;i++){
  const b=bars[i];tr[i]=i?Math.max(b.high-b.low,Math.abs(b.high-c[i-1]),Math.abs(b.low-c[i-1])):b.high-b.low;
  atr[i]=i>=14?avg(tr.slice(i-13,i+1)):NaN;ma[i]=i>=49?avg(c.slice(i-49,i+1)):NaN;
  if(i>=14){const changes=c.slice(i-14,i+1).slice(1).map((v,j)=>v-c[i-14+j]),g=avg(changes.map(x=>Math.max(0,x))),l=avg(changes.map(x=>Math.max(0,-x)));rsi[i]=l===0?100:100-100/(1+g/l);}else rsi[i]=NaN;
  if(i){const up=b.high-bars[i-1].high,dn=bars[i-1].low-b.low;pdm.push(up>dn&&up>0?up:0);mdm.push(dn>up&&dn>0?dn:0);}
  adx[i]=NaN;
  if(i>=15&&tr.slice(i-13,i+1).some(v=>v!==0)){const p=pdm.slice(i-14,i).reduce((a,b)=>a+b,0),m=mdm.slice(i-14,i).reduce((a,b)=>a+b,0);dx.push(p+m?100*Math.abs(p-m)/(p+m):0);if(dx.length>=14)adx[i]=avg(dx.slice(-14));}
  ten[i]=i>=8?(high(i-8,i+1)+low(i-8,i+1))/2:NaN;kij[i]=i>=25?(high(i-25,i+1)+low(i-25,i+1))/2:NaN;
  if(i>=26){sa[i]=(ten[i-26]+kij[i-26])/2;sb[i]=i>=77?(high(i-77,i-25)+low(i-77,i-25))/2:NaN;}else{sa[i]=NaN;sb[i]=NaN;}
 }
 return {bars,c,atr,ma,rsi,adx,ten,kij,sa,sb,high,low,cloud:(i:number)=>[Math.min(sa[i],sb[i]),Math.max(sa[i],sb[i])],dir:(i:number)=>c[i]>Math.max(sa[i],sb[i])?1:c[i]<Math.min(sa[i],sb[i])?-1:0};
}
export function fingerprint(m:ReturnType<typeof market>,i:number):Record<string,number>{
 const c=m.c[i],a=m.atr[i]||1,[bot,top]=m.cloud(i),hist=m.atr.slice(Math.max(0,i-500),i+1).filter(x=>Number.isFinite(x)&&x!==0);
 const f:Record<string,number>={cloud_dir:m.dir(i),cloud_thick_atr:Number.isFinite(top)?(top-bot)/a:0,dist_cloud_atr:Number.isFinite(top)?c>top?(c-top)/a:c<bot?(c-bot)/a:0:0,adx:round(m.adx[i]||0,1),atr_pct:hist.length?hist.filter(x=>x<=a).length/hist.length:.5,rsi:round(m.rsi[i]||50,1),ma_slope_atr:i>=73?(m.ma[i]-m.ma[i-24])/a:0,mom72_atr:i>=72?(c-m.c[i-72])/a:0,mom24_atr:i>=24?(c-m.c[i-24])/a:0,range_pos48:i>=48?(m.high(i-48,i)>m.low(i-48,i)?(c-m.low(i-48,i))/(m.high(i-48,i)-m.low(i-48,i)):.5):0};
 return Object.fromEntries(Object.entries(f).map(([k,v])=>[k,round(v)]));
}
/** Faithful target-direction rules from ai_dispatch.py, shared by live and counterfactuals. */
export function signals(m:ReturnType<typeof market>){
 const names=['ma50','ts72','ichimoku','price_action','mean_reversion','breakout','smc'],out:Record<string,number[]>={};
 for(const name of names){let pos=0,entry=-99,px=0,pend=0,level=0,pendI=-99;const seq:number[]=[];
  for(let i=0;i<m.bars.length;i++){
   const b=m.bars[i],c=b.close,a=m.atr[i],[bot,top]=m.cloud(i),cd=m.dir(i),prev=m.bars[i-1];
   if(name==='ma50'&&Number.isFinite(a)&&Number.isFinite(m.ma[i])){if(c>top+.5*a&&c>m.ma[i])pos=1;else if(c<bot-.5*a&&c<m.ma[i])pos=-1;}
   if(name==='ts72'&&i>=72&&Number.isFinite(a)){if(c>m.c[i-72]&&c>top+.5*a)pos=1;else if(c<m.c[i-72]&&c<bot-.5*a)pos=-1;else if(pos===1&&c<bot||pos===-1&&c>top)pos=0;}
   if(name==='ichimoku'&&i>=26&&Number.isFinite(m.kij[i])){const tk=sign(m.ten[i]-m.kij[i]),ch=c>m.c[i-26]?1:-1;if(cd&&cd===tk&&cd===ch)pos=cd;else if(!cd||tk===-pos)pos=0;if(pos&&(seq[i-1]??0)===0&&Number.isFinite(m.adx[i])&&m.adx[i]<20)pos=0;}
   if(name==='price_action'&&prev&&Number.isFinite(a)){const range=b.high-b.low;let sig=0;if(range>0){if((c>b.open&&prev.close<prev.open&&c>=prev.open&&b.open<=prev.close||(Math.min(b.open,c)-b.low)>2*range/3&&c>b.open)&&cd===1)sig=1;if((c<b.open&&prev.close>prev.open&&c<=prev.open&&b.open>=prev.close||(b.high-Math.max(b.open,c))>2*range/3&&c<b.open)&&cd===-1)sig=-1;}if(sig&&!pos){pos=sig;entry=i;px=c;}else if(pos&&(i-entry>=24||(c-px)*pos>=2*a||sig===-pos))pos=0;}
   if(name==='mean_reversion'&&Number.isFinite(m.rsi[i])){if(!pos){if(m.rsi[i]<30)pos=1;else if(m.rsi[i]>70)pos=-1;}else if(m.rsi[i]>=45&&m.rsi[i]<=55)pos=0;}
   if(i>=48){const hh=m.high(i-48,i),ll=m.low(i-48,i);if(name==='breakout'){if(c>hh)pos=1;else if(c<ll)pos=-1;}if(name==='smc'&&Number.isFinite(a)){if(c>hh){pend=1;level=hh;pendI=i;}else if(c<ll){pend=-1;level=ll;pendI=i;}if(pend&&!pos&&i>pendI&&Math.abs(c-level)<=.5*a){pos=pend;pend=0;}if(i-pendI>24)pend=0;if(pos===1&&c<ll||pos===-1&&c>hh)pos=0;}}
   seq.push(pos);
  }out[name]=seq;
 }return out;
}
/** Exact ai_dispatch_v3.segment_run, raw 0.02-lot dollars, final-close censoring.
 * The fourth argument is retained for runtime call compatibility; it cannot
 * affect a completed segment label. Stop-price convention matches research.
 */
export function simulateSegment(bars:HBar[],start:number,end:number,_nextOpen?:number){
 const m=market(bars),sigs=signals(m),pnls:Record<string,number>={};
 for(const [name,sig] of Object.entries(sigs)){let pos=0,entry=0,stop=0,pnl=0;
  const close=(px:number)=>{pnl+=(px-entry)*pos*2-.96;pos=0;};
  for(let i=start;i<end-1;i++){
   if(pos&&(pos===1?bars[i].low<=stop:bars[i].high>=stop))close(stop);
   const target=sig[i];
   if(target!==pos){
    if(pos)close(bars[i+1].open);
    if(target&&Number.isFinite(m.atr[i])){pos=target;entry=bars[i+1].open;stop=entry-pos*2*m.atr[i];}
   }
  }
  if(pos)close(bars[end-1].close);pnls[name]=pnl;
 }
 const result:Record<string,number>={trend:(pnls.ma50+pnls.ts72)/2,cash:0};
 for(const p of PLAYBOOKS)if(p!=='trend'&&p!=='cash')result[p]=pnls[p];return result;
}
/** Paper calibration: $500 module, R=1%=$5, cap=10%=$50. Not optimized. */
export const KILL=Object.freeze({window:30,minSegments:60,moduleBudget:500,riskFraction:.01,riskDollars:5,underperformance:300,drawdownCap:50,minLatchSegments:30});
export interface KillPoint {dispatch:number;fixed:number}
/** Call only with initial equity + completed-segment closing equity points.
 * Lag tests run at fixed 30-segment boundaries, never overlapping windows.
 * Drawdown uses all points since external review reset, independent of fixed.
 */
export function killReason(curve:KillPoint[]){
 if(curve.length<2)return '';
 let peak=curve[0].dispatch;
 for(const point of curve){peak=Math.max(peak,point.dispatch);if(peak-point.dispatch>KILL.drawdownCap)return 'Dispatch portfolio drawdown breaches $50 cap';}
 const completed=curve.length-1;
 if(completed<KILL.minSegments||completed%KILL.window!==0)return '';
 const lag=(a:number,b:number)=>(curve[b].dispatch-curve[a].dispatch)-(curve[b].fixed-curve[a].fixed);
 if(lag(completed-60,completed-30)<=-KILL.underperformance&&lag(completed-30,completed)<=-KILL.underperformance)return 'Paired lag >= $300 (2R/decision) in two consecutive non-overlapping 30-segment windows';
 return '';
}
export interface KillLatch {reason:string;trippedAt:number|null}
/** Persist alongside runtime state. A review request never auto-clears a latch. */
export function advanceKillLatch(latch:KillLatch,curve:KillPoint[]):KillLatch{
 if(latch.reason)return latch;
 const reason=killReason(curve);
 return reason?{reason,trippedAt:curve.length-1}:latch;
}
export function canResetKill(latch:KillLatch,completed:number,externalReview=false){
 return !!latch.reason&&latch.trippedAt!==null&&completed-latch.trippedAt>=KILL.minLatchSegments&&externalReview;
}
