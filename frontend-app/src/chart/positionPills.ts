import type {IChartApi,IPanePrimitive,ISeriesApi,IPrimitivePaneRenderer} from 'lightweight-charts';
import {averagePositions,type ChartPosition} from './terminal';
/** Pane drawing follows native price scaling, zoom and resize; no DOM drift. */
export function attachPositionPills(chart:IChartApi,candle:ISeriesApi<'Candlestick'>,positions:ChartPosition[]){
 const specs=positions.flatMap(p=>{
  const amount=(price:number)=>(price-p.avgPrice)*(p.side==='buy'?1:-1)*p.lot*p.contractSize;
  const rows=[{price:p.avgPrice,text:p.pending?'待成交':`成本 ${p.magic??'SIM'}`,color:'#0787ac'}];
  if(p.pending)return rows;
  if(p.sl)rows.push({price:p.sl,text:amount(p.sl)>=0?`保本 +$${amount(p.sl).toFixed(2)}`:`止损 -$${Math.abs(amount(p.sl)).toFixed(2)}`,color:amount(p.sl)>=0?'#8054bf':'#ba4869'});
  if(p.tp)rows.push({price:p.tp,text:`止盈 ${amount(p.tp)>=0?'+':'-'}$${Math.abs(amount(p.tp)).toFixed(2)}`,color:'#128465'});
  if(p.sl!==p.avgPrice)rows.push({price:p.avgPrice,text:'保本 $0',color:'#8054bf'});
  return rows;
 });
 for(const row of averagePositions(positions.filter(p=>!p.pending)))specs.push({price:row.price,text:`均价 ${row.side==='buy'?'多':'空'}`,color:'#68718c'});
 const renderer:IPrimitivePaneRenderer={draw:target=>target.useMediaCoordinateSpace(({context:c,mediaSize:size})=>{
  let previous=-32;
  const visible=specs.map(s=>({...s,y:candle.priceToCoordinate(s.price)})).filter((s):s is typeof s & {y:number}=>s.y!==null&&s.y>=12&&s.y<size.height-12).sort((a,b)=>a.y-b.y);
  c.save();c.font='11px system-ui, sans-serif';
  for(const row of visible){const y=Math.min(size.height-16,Math.max(row.y,previous+26));previous=y;
   const width=c.measureText(row.text).width+20,x=size.width-width-8;
   c.fillStyle='#ffffffef';c.strokeStyle=row.color+'50';c.lineWidth=1;c.beginPath();c.roundRect(x,y-11,width,22,8);c.fill();c.stroke();c.fillStyle=row.color;c.fillText(row.text,x+10,y+4);
  }c.restore();
 })};
 const primitive:IPanePrimitive={paneViews:()=>[{zOrder:()=> 'top',renderer:()=>renderer}]};
 chart.panes()[0].attachPrimitive(primitive);
 return()=>{try{chart.panes()[0]?.detachPrimitive(primitive);}catch{/* chart already disposed during route unmount */}};
}
