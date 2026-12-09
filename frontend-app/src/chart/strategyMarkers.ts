import type {Bar} from './indicators';
import type {TradeSignal} from './overlays';
import {LIVE_STRATEGIES,strategySignals,type StrategyKey} from '../Strategy/spotStrategies';
export interface StrategyMarker extends TradeSignal {strategyKey:StrategyKey}
/** Read-only signal-frame projection; never emits orders or SignalBus fills. */
export function computeStrategyMarkers(bars:Bar[],nowSeconds:number):StrategyMarker[]{
 const closed=bars.filter(b=>Number(b.time)+300<=nowSeconds);
 return LIVE_STRATEGIES.flatMap(strategy=>strategySignals(closed,strategy.key).flatMap((s,i)=>s?[{time:Number(closed[i].time),side:s.dir===1?'buy' as const:'sell' as const,price:closed[i].close,strategyKey:strategy.key,label:`${s.dir===1?'BUY':'SELL'} ${strategy.magic===52001?'红线':'黄线'}`}]:[])).sort((a,b)=>Number(a.time)-Number(b.time));
}
