export const MODULES=[{key:'ultra_b',name:'ULTRA-B',magic:52001},{key:'pro_dyn_g2_causal',name:'PRO-DYN+G2 causal',magic:52002},{key:'dispatch',name:'AI Dispatch v2',magic:52005},{key:'fixed',name:'Fixed Round-3',magic:52006}] as const;
const LEGS=['ma50','ts72','ichimoku','price_action'];
export function moduleKey(key:string){return /^(dispatch|fixed):/.test(key)?key.split(':')[0]:key;}
export function isDispatchKey(key:string){return /^(dispatch|fixed):(ma50|ts72|ichimoku|price_action)$/.test(key);}
export function magicFor(key:string){return MODULES.find(m=>m.key===moduleKey(key))?.magic??0;}
export function validModulePosition(p:{strategyKey:string;magic:number;lot:number;sl:number|null;tp:number|null;entry_price:number}){return magicFor(p.strategyKey)===p.magic&&p.magic!==0&&Number.isFinite(p.entry_price)&&p.entry_price>0&&p.sl!==null&&Number.isFinite(p.sl)&&p.sl>0&&Number.isFinite(p.lot)&&(isDispatchKey(p.strategyKey)?p.lot>=.005&&p.lot<=.02:p.lot>=.01&&p.lot<=.03)&&((isDispatchKey(p.strategyKey)&&p.tp===null)||(p.tp!==null&&Number.isFinite(p.tp)&&p.tp>0));}
export const MAX_NEW_POSITIONS=LEGS.length;
