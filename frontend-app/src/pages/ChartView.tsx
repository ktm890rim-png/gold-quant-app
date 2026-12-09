import {useEffect,useMemo,useRef,useState,useSyncExternalStore} from 'react';
import {CandlestickSeries,LineSeries,LineStyle,createChart,createTextWatermark} from 'lightweight-charts';
import type {IChartApi,IPriceLine,IPanePrimitive,IPrimitivePaneRenderer,ISeriesApi,MouseEventParams,UTCTimestamp} from 'lightweight-charts';
import researchSeed from '../Strategy/dispatch/data/seed.json';
import {watchCandles} from '../services/bitget';
import {ema,type Bar} from '../chart/indicators';
import {DESK_LIGHT,lightChartColor} from '../chart/deskTheme';
import {normalizePositions,averagePositions} from '../chart/terminal';
import {createPositionPriceLines,removePositionLines,setSignalMarkers,buildSignalMarkers,type TradeSignal} from '../chart/overlays';
import {attachPositionPills} from '../chart/positionPills';
import {computeStrategyMarkers} from '../chart/strategyMarkers';
import {getDispatchSnapshot,subscribeDispatch} from '../Strategy/dispatch/runtime';
import {registerAgentChartResolver,refreshAgentChartGoto} from '../chart/agentBridge';
import {paperTrader} from '../Strategy/paperTrader';
import {signalBus} from '../Strategy/signalBus';
import '../chart/chart-desk.css';
export const TIMEFRAMES=['M1','M5','M15','H1','H4','D1'] as const;
export type Timeframe=typeof TIMEFRAMES[number];
const TF_SECONDS:Record<Timeframe,number>={M1:60,M5:300,M15:900,H1:3600,H4:14400,D1:86400};
const TF_LABELS=['1m','5m','15m','1H','4H','1D'];
const toUnixSeconds=(t:number|string)=>typeof t==='number'?t>1e12?Math.floor(t/1000):t:Date.parse(t)/1000;
const date=(seconds:number)=>new Date(seconds*1000).toLocaleString('zh-CN',{timeZone:'UTC',hour12:false});
export default function ChartView(){
 const [timeframe,setTimeframe]=useState<Timeframe>('M5');
 const [bars,setBars]=useState<Bar[]>([]),[m5,setM5]=useState<Bar[]>([]);
 const [label,setLabel]=useState('等待真实历史 · 离线时不生成价格');
 const [now,setNow]=useState(()=>Date.now()/1000);
 const [hoverTime,setHoverTime]=useState<number|null>(null);
 const [visibleRange,setVisibleRange]=useState<{from:number;to:number}|null>(null);
 const [positions,setPositions]=useState(()=>normalizePositions(paperTrader.getState().positions,'PAPER'));
 const dispatch=useSyncExternalStore(subscribeDispatch,getDispatchSnapshot,getDispatchSnapshot);
 const containerRef=useRef<HTMLDivElement|null>(null),chartRef=useRef<IChartApi|null>(null);
 const candleRef=useRef<ISeriesApi<'Candlestick'>|null>(null),emaRef=useRef<ISeriesApi<'Line'>|null>(null);
 const priceLinesRef=useRef<IPriceLine[]>([]),detachMarkersRef=useRef<(()=>void)|null>(null);
 const markerSignalsRef=useRef(new Map<string,TradeSignal>());
 const barsRef=useRef<Bar[]>([]),timeframeRef=useRef<Timeframe>('M5'),loadedTimeframeRef=useRef<Timeframe|null>(null);
 const fittedTimeframe=useRef<Timeframe|null>(null);
 barsRef.current=bars;timeframeRef.current=timeframe;
 useEffect(()=>{const id=setInterval(()=>setNow(Date.now()/1000),1000);return()=>clearInterval(id);},[]);
 useEffect(()=>paperTrader.subscribe(()=>setPositions(normalizePositions(paperTrader.getState().positions,'PAPER'))),[]);
 useEffect(()=>watchCandles('M5',snapshot=>setM5(snapshot.bars)),[]);
 useEffect(()=>{const fallback=timeframe==='H1'?researchSeed.map(b=>({...b,time:Number(b.time)})):[];setBars(fallback);loadedTimeframeRef.current=timeframe;setLabel(fallback.length?'本地 main_M5_H1 研究历史 · STALE · 非实时报价':'等待真实历史 · 无行情');setVisibleRange(null);setHoverTime(null);return watchCandles(timeframe,snapshot=>{loadedTimeframeRef.current=timeframe;if(snapshot.bars.length){setBars(snapshot.bars);setLabel(snapshot.label);}else if(!fallback.length){setBars([]);setLabel(snapshot.label);}});},[timeframe]);
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const chart = createChart(el, {
      ...DESK_LIGHT.chartOptions,
      width: el.clientWidth,
      height: Math.max(el.clientHeight, 520),
      layout: { ...DESK_LIGHT.chartOptions.layout, panes: { separatorColor: '#e2e7f2', separatorHoverColor: '#0899c9', enableResize: true } },
    });
    chartRef.current = chart;
    const candle = chart.addSeries(CandlestickSeries, { ...DESK_LIGHT.candleOptions, priceLineVisible: true, lastValueVisible: true }, 0);
    candleRef.current = candle;

    const watermark = createTextWatermark(chart.panes()[0], { horzAlign: 'center', vertAlign: 'center', lines: [{ text: 'Gold Quant · XAUUSD', color: 'rgba(139,147,167,0.12)', fontSize: 24, fontFamily: 'ui-monospace, monospace' }] });
    // Resolve only loaded, visible bars. Gotos never change the visible range.
    const unregisterAgent = registerAgentChartResolver((time, price) => {
      if (loadedTimeframeRef.current !== timeframeRef.current) return null;
      const step = TF_SECONDS[timeframeRef.current];
      const bar = barsRef.current.find(b => time >= Number(b.time) && time < Number(b.time) + step);
      if (!bar) return null;
      const x = chart.timeScale().timeToCoordinate(Number(bar.time) as UTCTimestamp);
      const y = candle.priceToCoordinate(price);
      const size = chart.paneSize(0);
      if (x === null || y === null || x < 0 || x > size.width || y < 0 || y > size.height) return null;
      return { x, y };
    });
    let idleTimer: ReturnType<typeof setTimeout> | undefined;
    let interacting = false;
    const interact = () => {
      if (!interacting) {
        interacting = true;
        signalBus.emit({ type: 'CHART_INTERACT_START', ts: Date.now() });
      }
      clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        interacting = false;
        signalBus.emit({ type: 'CHART_INTERACT_END', ts: Date.now() });
      }, 1500);
    };
    const crosshair = (param: MouseEventParams) => {
      setHoverTime(typeof param.time === 'number' ? param.time : null);
      if (param.point) interact();
    };
    const rangeChanged = () => {
      refreshAgentChartGoto();
      const range=chart.timeScale().getVisibleRange();
      setVisibleRange(range?{from:Number(range.from),to:Number(range.to)}:null);
    };
    const click = (param: MouseEventParams) => {
      const id = param.hoveredInfo?.objectId ?? param.hoveredObjectId;
      const signal = typeof id === 'string' ? markerSignalsRef.current.get(id) : undefined;
      if (signal) signalBus.emit({ type: 'AGENT_GOTO', time: toUnixSeconds(signal.time), price: signal.price, ts: Date.now() });
    };
    chart.subscribeCrosshairMove(crosshair);
    chart.subscribeClick(click);
    chart.timeScale().subscribeVisibleLogicalRangeChange(rangeChanged);
    el.addEventListener('pointerdown', interact);
    el.addEventListener('pointermove', interact);
    el.addEventListener('wheel', interact, { passive: true });
    window.addEventListener('pointerup', interactAfterDrag);
    function interactAfterDrag() { if (interacting) interact(); }

    // A native pane overlay follows zoom/scroll without adding data or changing autoscale.
    let highlight: { time: number; color: string } | null = null;
    let highlightTimer: ReturnType<typeof setTimeout> | undefined;
    let redrawHighlight = () => {};
    const highlightRenderer: IPrimitivePaneRenderer = {
      draw: target => target.useMediaCoordinateSpace(({ context, mediaSize }) => {
        if (!highlight || loadedTimeframeRef.current !== timeframeRef.current) return;
        const signalTime = highlight.time;
        const step = TF_SECONDS[timeframeRef.current];
        const index = barsRef.current.findIndex(b => signalTime >= Number(b.time) && signalTime < Number(b.time) + step);
        if (index < 0) return;
        const scale = chart.timeScale();
        const left = scale.logicalToCoordinate((index - 0.5) as import('lightweight-charts').Logical);
        const right = scale.logicalToCoordinate((index + 0.5) as import('lightweight-charts').Logical);
        if (left === null || right === null) return;
        context.save();
        context.fillStyle = highlight.color;
        context.fillRect(left, 0, right - left, mediaSize.height);
        context.restore();
      }),
    };
    const highlightOverlay: IPanePrimitive = {
      attached: ({ requestUpdate }) => { redrawHighlight = requestUpdate; },
      paneViews: () => [{ zOrder: () => 'top', renderer: () => highlightRenderer }],
    };
    chart.panes()[0].attachPrimitive(highlightOverlay);
    const unsubscribeSignals = signalBus.subscribe(event => {
      if (event.type !== 'SIGNAL_LONG' && event.type !== 'SIGNAL_SHORT') return;
      highlight = { time: (event.barTime ?? event.ts) / 1000, color: event.type === 'SIGNAL_LONG' ? 'rgba(46,230,168,0.18)' : 'rgba(255,94,122,0.18)' };
      clearTimeout(highlightTimer);
      redrawHighlight();
      highlightTimer = setTimeout(() => { highlight = null; redrawHighlight(); }, 5000);
    });

    const ro = new ResizeObserver((entries) => {
      const { width, height } = entries[0]?.contentRect ?? { width: 0, height: 0 };
      if (width > 0 && height > 0) {
        chart.applyOptions({ width: Math.floor(width), height: Math.max(Math.floor(height), 520) });
        refreshAgentChartGoto();
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      unregisterAgent();
      unsubscribeSignals();
      clearTimeout(idleTimer);
      clearTimeout(highlightTimer);
      el.removeEventListener('pointerdown', interact);
      el.removeEventListener('pointermove', interact);
      el.removeEventListener('wheel', interact);
      window.removeEventListener('pointerup', interactAfterDrag);
      if (interacting) signalBus.emit({ type: 'CHART_INTERACT_END', ts: Date.now() });
      chart.unsubscribeClick(click);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(rangeChanged);
      chart.panes()[0].detachPrimitive(highlightOverlay);
      detachMarkersRef.current?.();
      detachMarkersRef.current = null;
      chart.unsubscribeCrosshairMove(crosshair);
      watermark.detach();

      chart.remove();
      chartRef.current = null;
      candleRef.current = null;
      emaRef.current = null;
      fittedTimeframe.current = null;

      priceLinesRef.current = [];


    };
  }, []);


 useEffect(()=>{
  const chart=chartRef.current,candle=candleRef.current;if(!chart||!candle)return;
  candle.setData(bars.map(b=>({...b,time:Number(b.time) as UTCTimestamp})));
  if(!emaRef.current)emaRef.current=chart.addSeries(LineSeries,{color:'#7c69c6',lineWidth:1,priceLineVisible:false,lastValueVisible:false,title:'EMA20'});
  emaRef.current.setData(ema(bars,20).filter(p=>p.value!==null&&Number.isFinite(p.value)).map(p=>({time:Number(p.time) as UTCTimestamp,value:p.value!})));
  if(bars.length&&fittedTimeframe.current!==timeframe){chart.timeScale().setVisibleLogicalRange({from:Math.max(0,bars.length-90),to:bars.length+4});fittedTimeframe.current=timeframe;}
  refreshAgentChartGoto();
 },[bars,timeframe]);
 const signals=useMemo(()=>computeStrategyMarkers(m5,now),[m5,Math.floor(now/300)]);
 const projected=useMemo(()=>{
  // An M5 signal cannot be assigned to an invented M1 candle. Map only existing bars.
  const times=new Set(bars.map(b=>Number(b.time))),step=TF_SECONDS[timeframe];
  return signals.map(s=>({...s,time:Math.floor(Number(s.time)/step)*step})).filter(s=>times.has(Number(s.time)));
 },[signals,bars,timeframe]);
 useEffect(()=>{
  const candle=candleRef.current;if(!candle)return;
  detachMarkersRef.current?.();markerSignalsRef.current.clear();
  const visible=projected.filter(s=>!visibleRange||Number(s.time)>=visibleRange.from&&Number(s.time)<=visibleRange.to);
  const lastLabel:Record<string,number>={};
  const markers=visible.flatMap((s,i)=>{
   const id=`agent-signal-${i}`;markerSignalsRef.current.set(id,s);
   const textKey=s.strategyKey+s.side,index=bars.findIndex(b=>Number(b.time)===Number(s.time));
   const show=lastLabel[textKey]===undefined||index-lastLabel[textKey]>=8;if(show)lastLabel[textKey]=index;
   return buildSignalMarkers([{...s,label:show?s.label:''}]).map(marker=>({...marker,id,size:.65,color:s.strategyKey==='ultra_b'?'#cb4b69':'#a87a16'}));
  });
  detachMarkersRef.current=setSignalMarkers(candle,markers);
  return()=>{detachMarkersRef.current?.();detachMarkersRef.current=null;};
 },[projected,visibleRange,bars]);
 useEffect(()=>{
  const candle=candleRef.current;if(!candle)return;
  removePositionLines(candle,priceLinesRef.current);priceLinesRef.current=[];
  for(const p of positions)priceLinesRef.current.push(...createPositionPriceLines(candle,{entry:p.avgPrice,stopLoss:p.sl,takeProfit:p.tp,side:p.side,lot:p.lot,contractSize:p.contractSize,pending:p.pending,breakeven:true,label:String(p.magic??'SIM')}));
  for(const a of averagePositions(positions.filter(p=>!p.pending)))priceLinesRef.current.push(candle.createPriceLine({price:a.price,color:'#68718c',lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:true,title:'均价'}));
  priceLinesRef.current.forEach(line=>line.applyOptions({color:lightChartColor(line.options().color),title:''}));
  if(chartRef.current)return attachPositionPills(chartRef.current,candle,positions);
 },[positions]);
 const selected=bars.find(b=>Number(b.time)===hoverTime)??bars[bars.length-1];
 const latest=signals[signals.length-1];
 const inWindow=projected.some(s=>!visibleRange||Number(s.time)>=visibleRange.from&&Number(s.time)<=visibleRange.to);
 return <div className="chart-desk-light owner-chart">
  <header className="owner-chart-heading"><div><small>GOLD QUANT / MARKET</small><h1>XAUUSD<span>.s</span></h1></div><span>蜡烛 · EMA20</span></header>
  <section className="owner-chart-card" aria-label="Professional chart terminal">
   <div className="owner-chart-toolbar"><div className="owner-timeframes" role="group" aria-label="周期切换">{TIMEFRAMES.map((tf,i)=><button type="button" key={tf} aria-pressed={timeframe===tf} onClick={()=>setTimeframe(tf)}>{TF_LABELS[i]}</button>)}</div>
   <div className="owner-ohlc" aria-label="OHLC 数据窗口">{(['open','high','low','close'] as const).map((k,i)=><span key={k}><small>{['O','H','L','C'][i]}</small><b>{selected?selected[k].toFixed(2):'—'}</b></span>)}</div></div>
   <div className="owner-canvas" ref={containerRef} data-agent-chart="true"/>
   {!bars.length&&<p className="owner-chart-empty">等待 {TF_LABELS[TIMEFRAMES.indexOf(timeframe)]} 真实 K 线<br/><small>离线时可查看 1H 本地研究历史；不插值生成分钟价格。</small></p>}
   <footer>{selected?date(Number(selected.time))+' UTC':'无行情'}<span>历史信号仅供观察 · PAPER / DRY_RUN</span></footer>
  </section>
  <section className="owner-signal-strip" aria-label="信号与决策"><div><small>52001 红线 / 52002 黄线</small><p>{inWindow?'窗口内信号已标注':latest?`最近信号 ${date(Number(latest.time))} UTC · ${latest.label} @ ${latest.price.toFixed(2)}`:'最近信号 — 等待可用 M5 历史'}</p></div><div className="owner-decision">52005 {dispatch.decision.choice.join(' + ')}<span>52006 固定 MA50 + TS72</span></div></section>
  <section className="owner-protection" aria-label="持仓保护"><h2>持仓保护 <small>{positions.length} 笔</small></h2>{positions.length?positions.map(p=><p key={p.ticket}>{p.magic} · {p.side.toUpperCase()} {p.lot.toFixed(2)} lot · 成本 {p.avgPrice.toFixed(2)} · 止损 {p.sl?.toFixed(2)??'—'} · 止盈 {p.tp?.toFixed(2)??'—'}</p>):<p>暂无持仓 · 成本、止损、止盈与保本线将在持仓后自动显示。</p>}</section>
  <p className="owner-chart-source">{label}</p>
 </div>;
}
