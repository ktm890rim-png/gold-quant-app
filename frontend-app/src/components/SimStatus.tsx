import {useEffect,useState,useSyncExternalStore} from 'react';
import {MODULES,moduleKey} from '../Strategy/dispatch/accounts';
import {getDispatchSnapshot,subscribeDispatch} from '../Strategy/dispatch/runtime';
import {getLiveSnapshot,subscribeLive,strategyStats} from '../Strategy/liveRuntime';
import {paperTrader} from '../Strategy/paperTrader';
import {simJournal} from '../Strategy/simJournal';
const money=(n:number)=>n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const stamp=(ts:number)=>new Date(ts).toLocaleString('zh-CN',{timeZone:'UTC',hour12:false});
export default function SimStatus({standalone=false}:{standalone?:boolean}){
 const logs=useSyncExternalStore(simJournal.subscribe,simJournal.getSnapshot,simJournal.getSnapshot);
 const live=useSyncExternalStore(subscribeLive,getLiveSnapshot,getLiveSnapshot);
 const dispatch=useSyncExternalStore(subscribeDispatch,getDispatchSnapshot,getDispatchSnapshot);
 const [paper,setPaper]=useState(()=>paperTrader.getState());
 const [now,setNow]=useState(Date.now);
 useEffect(()=>paperTrader.subscribe(()=>setPaper(paperTrader.getState())),[]);
 useEffect(()=>{const id=setInterval(()=>setNow(Date.now()),1000);return()=>clearInterval(id);},[]);
 return <section className={`sim-status${standalone?' sim-standalone':''}`} aria-label="四模块运行状态">
  <header className="sim-heading"><div><small>PAPER ENGINE / 04 MODULES</small><h2>模拟盘运行状态</h2><p>前台推进 · 关页面暂停 · {simJournal.persistenceLabel}</p></div><span className="sim-mode">DRY_RUN</span></header>
  <div className="sim-module-grid">{MODULES.map(m=>{
   const h1=m.magic>=52005,step=h1?3600:300,rows=logs.filter(r=>r.key===m.key).slice(-5),last=rows[rows.length-1],stats=strategyStats(m.key);
   const positions=paper.positions.filter(p=>moduleKey(p.strategyKey)===m.key);
   const observed=h1?dispatch.lastTick:live.lastTick;
   const fresh=!!observed&&now-observed<10000&&now>=observed;
   const left=step-Math.floor(now/1000)%step;
   return <article className="sim-module" key={m.magic} data-module={m.magic}>
    <div className="sim-module-top"><span>{m.magic} / {h1?'H1':'M5'}</span><span className={`sim-state${fresh?' is-running':''}`}>{fresh?'运行中':'等待信号'}</span></div>
    <h3>{m.name}</h3><p className="sim-reason">{fresh?'观察实时闭合 K 线':'等待有效实时报价 · 历史种子不入场'}</p>
    <dl className="sim-metrics"><div><dt>余额</dt><dd>${money(500+stats.pnl)}</dd></div><div><dt>权益</dt><dd>${money(stats.equity)}</dd></div><div><dt>持仓</dt><dd>{positions.length}<small> 笔</small></dd></div><div><dt>收盘倒计时</dt><dd>{fresh?`${Math.floor(left/60).toString().padStart(2,'0')}:${(left%60).toString().padStart(2,'0')}`:'—'}<small>{fresh?'':' 等待行情'}</small></dd></div></dl>
    <p className="sim-evaluation">最近评估 <time>{last?stamp(last.ts)+' UTC':'尚无实时闭合柱'}</time></p>
    {positions.map(p=><p className="sim-position" key={p.ticket}>{p.action.toUpperCase()} {p.lot} lot · 成本 {money(p.entry_price)} · SL {p.sl===null?'—':money(p.sl)} · TP {p.tp===null?'—':money(p.tp)}</p>)}
    <div className="sim-log" aria-label={`${m.magic} 最近五条日志`}><span>ENGINE JOURNAL / LAST 5</span>{rows.length?rows.map(r=><p key={r.barTime}><time>{new Date(r.ts).toISOString().slice(11,19)}</time>{r.message}</p>):<p>等待第一根实时闭合柱；不回放历史交易。</p>}</div>
   </article>;
  })}</div>
 </section>;
}
