import type { Bar } from '../chart/indicators';

export const LIVE_STRATEGIES = [
  { key: 'ultra_b', magic: 52001, name: 'ULTRA-B 红线' },
  { key: 'pro_dyn_g2_causal', magic: 52002, name: 'PRO-DYN+G2 causal 黄线' },
] as const;
export type StrategyKey = typeof LIVE_STRATEGIES[number]['key'];
export interface StrategySignal { dir: number; stop: number; tp: number; score: number; lot: number; kind: string; expiryBar?: number }
interface Swing { idx: number; price: number; kind: 'H' | 'L'; confirm: number }
interface Candidate { idx: number; dir: number; stop: number; tp: number; width: number }
interface Mother extends Candidate { entry: number; score: number; entryIdx: number }
const finite = Number.isFinite;
const sum = (xs: number[]) => xs.reduce((a,b)=>a+b,0);
export function atrValues(bars: Bar[]): number[] {
  let value = NaN;
  const tr = bars.map((b,i)=>Math.max(b.high-b.low,i?Math.abs(b.high-bars[i-1].close):0,i?Math.abs(b.low-bars[i-1].close):0));
  return tr.map((v,i)=> { if(i<13)return NaN; value=i===13?sum(tr.slice(0,14))/14:(v+13*value)/14; return value; });
}
function atrBase(atr: number[]): number[] {
 const window:number[]=[];
 return atr.map(v=>{if(finite(v)){window.push(v);if(window.length>40)window.shift();}return window.length===40?sum(window)/40:NaN;});
}
function efficiency(bars: Bar[],i:number):number {
 if(i<20)return NaN;
 let den=0; for(let k=i-19;k<=i;k++)den+=Math.abs(bars[k].close-bars[k-1].close);
 return den>0?Math.abs(bars[i].close-bars[i-20].close)/den:NaN;
}
function confirmSwing(bars:Bar[],i:number):Swing|null {
 if(i<6)return null;
 const k=i-3, w=bars.slice(k-3,i+1), hi=bars[k].high,lo=bars[k].low;
 if(w.every(b=>b.high<=hi)&&w.filter(b=>b.high===hi).length===1)return {idx:k,price:hi,kind:'H',confirm:i};
 if(w.every(b=>b.low>=lo)&&w.filter(b=>b.low===lo).length===1)return {idx:k,price:lo,kind:'L',confirm:i};
 return null;
}
function appendSwing(swings:Swing[],s:Swing|null):void {
 if(!s)return;
 const last=swings[swings.length-1];
 if(last?.kind===s.kind){if(s.kind==='H'?s.price>last.price:s.price<last.price)swings[swings.length-1]=s;}
 else swings.push(s);
}
/** E1 5 impulse legs + ABC; source's first qualifying candle wins each pattern. */
function candidates(bars:Bar[],atr:number[],swings:Swing[],end=bars.length):Candidate[] {
 const legs=swings.slice(1).map((b,k)=>({a:swings[k],b,dir:b.price>swings[k].price?1:-1,size:Math.abs(b.price-swings[k].price)}));
 const out:Candidate[]=[];
 for(let j=0;j<legs.length-7;j++) {
  const imp=legs.slice(j,j+5), d=imp[0].dir;
  if(imp.some((l,t)=>l.dir!==(t%2===0?d:-d)))continue;
  if(!(imp[2].size>=imp[0].size&&imp[2].size>=imp[4].size))continue;
  const net=Math.abs(imp[4].b.price-imp[0].a.price),at=atr[imp[4].b.idx];
  if(!finite(at)||at<=0||net<3*at)continue;
  if(d===1?imp[3].b.price<=imp[0].b.price:imp[3].b.price>=imp[0].b.price)continue;
  const cor=legs.slice(j+5,j+8);
  if(cor.some((l,t)=>l.dir!==(t%2===0?-d:d)))continue;
  if(d===1?cor[2].b.price>=cor[0].b.price:cor[2].b.price<=cor[0].b.price)continue;
  const ext=cor[2].b.price,confirm=cor[2].b.confirm;
  for(let i=confirm+1;i<Math.min(end,confirm+25);i++) {
   if(!finite(atr[i])||atr[i]<=0)continue;
   const b=bars[i],body=b.close-b.open;
   if(d*body>=.3*atr[i]&&d*(b.close-bars[i-1].close)>0) {
    // Original E1 requires positive risk against ext +/- .2 ATR before Q1 tightening.
    if(d*(b.close-ext)+.2*atr[i]>0){const risk=Math.abs(b.close-ext);if(risk>0)out.push({idx:i,dir:d,stop:ext,tp:b.close+d*1.5*risk,width:net});}
    break;
   }
  }
 }
 return out;
}
export function tGateBlocked(seconds:number,score:number):boolean {
 const d=new Date(seconds*1000);
 return (d.getUTCHours()===12&&d.getUTCMinutes()<=25)||(d.getUTCHours()===19&&score<95);
}
function health(bars:Bar[],i:number,s:Candidate):number {
 const er=efficiency(bars,i),risk=s.dir*(bars[i].close-s.stop);
 if((finite(er)&&er>=.35)||!(s.width>0&&s.width<=45)||risk<1)return 0;
 const rbr=risk/s.width;
 if(s.dir===1?rbr<.20:!(s.width>=30||rbr<=.25))return 0;
 if(s.dir===1&&s.width>=25&&s.width<=35)return 95;
 if(s.dir===-1&&s.width>=30&&s.width<=35)return 85;
 if(s.dir===1&&s.width<25)return 80;
 return 70;
}
export function revivalConfirmation(parent: {entry:number;stop:number;score:number;dir:number},bar:Bar,next?:Bar):'now'|'next'|null {
 const risk=Math.abs(parent.entry-parent.stop),d=parent.dir;
 if(parent.score<80||risk<4)return null;
 if((d===1?parent.stop-bar.low:bar.high-parent.stop)/risk>.18)return null;
 if(d*(bar.close-parent.stop)>0)return 'now';
 if(!next)return 'next';
 return d*(next.close-parent.stop)>0&&d*(next.close-(bar.open+bar.close)/2)>0?'now':null;
}
/** Faithful signal-frame port. PRO swings are confirmed online; ULTRA preserves the
 * source's prefix compression. Call only with bars CLOSED at the decision time.
 * Shadow mothers match Python source-close eligibility, not actual paper fills. */
export function strategySignals(bars:Bar[],key:StrategyKey):(StrategySignal|null)[] {
 const n=bars.length,out:(StrategySignal|null)[]=Array(n).fill(null);
 if(n<28)return out;
 const ultra=key==='ultra_b',atr=atrValues(bars),base=atrBase(atr),swings:Swing[]=[];
 const byIndex=new Map<number,Candidate[]>();
 if(ultra){for(let i=0;i<n;i++)appendSwing(swings,confirmSwing(bars,i));for(const s of candidates(bars,atr,swings)){const arr=byIndex.get(s.idx)??[];arr.push(s);byIndex.set(s.idx,arr);}}
 let mother:Mother|null=null,waiting:{parent:Mother;bar:Bar;idx:number}|null=null;
 const revivals:{parent:Mother;idx:number;stopIdx:number}[]=[];
 function emit(i:number,p:Mother,kind:string,stopIdx?:number) {
  if(out[i])return;
  const risk=Math.abs(p.entry-p.stop);
  const lot=p.score>=80&&(!ultra||risk<=12.5)?.03:.02;
  // BaseStrategy.finalize_signals rejects wrong-sided protection at signal close.
  if(p.stop<=0||p.tp<=0||p.dir*(bars[i].close-p.stop)<=0)return;
  out[i]={dir:p.dir,stop:p.stop,tp:p.tp,score:p.score,lot,kind,...(stopIdx===undefined?{}:{expiryBar:stopIdx+30})};
 }
 for(let i=0;i<n;i++) {
  let current:Candidate[];
  if(ultra)current=byIndex.get(i)??[];
  else {
   appendSwing(swings,confirmSwing(bars,i));
   let first=swings.length;while(first>0&&swings[first-1].confirm>=i-24)first--;
   current=candidates(bars,atr,swings.slice(Math.max(0,first-8)),i+1).filter(s=>s.idx===i);
  }
  let exited=false,revival:{parent:Mother;idx:number;stopIdx:number}|null=null;
  if(waiting){const w=waiting;if(revivalConfirmation(w.parent,w.bar,bars[i])==='now')revival={parent:w.parent,idx:i,stopIdx:w.idx};waiting=null;}
  if(mother&&i>mother.entryIdx){
   const p=mother,b=bars[i],stopped=p.dir===1?b.low<=p.stop:b.high>=p.stop,target=p.dir===1?b.high>=p.tp:b.low<=p.tp;
   if(stopped||target){if(stopped){const c=revivalConfirmation(p,b);if(c==='now')revival={parent:p,idx:i,stopIdx:i};else if(c==='next')waiting={parent:p,bar:b,idx:i};}mother=null;exited=true;}
  }
  if(!mother&&!exited&&current.length){
   const s=current[0],score=health(bars,i,s),risk=Math.abs(bars[i].close-s.stop);
   if(score&&(!ultra||!tGateBlocked(Number(bars[i].time),score))&&risk>0&&finite(base[i])&&risk<=3.8*base[i]){
    mother={...s,entry:bars[i].close,entryIdx:i,score};emit(i,mother,ultra?'base':'pro_dyn');
   }
  }
  if(revival){if(ultra)revivals.push(revival);else emit(i,revival.parent,'g2_causal',revival.stopIdx);}
 }
 // ULTRA frame writes all base entries before revivals (base wins collisions).
 for(const r of revivals)emit(r.idx,r.parent,'g2',r.stopIdx);
 return out;
}
