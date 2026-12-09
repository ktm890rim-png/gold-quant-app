export interface SimLog {key:string;barTime:number;ts:number;message:string}
type Store=Pick<Storage,'getItem'|'setItem'>;
const STORAGE='gold-sim-heartbeat-v20';
export class SimJournal {
 persistenceLabel='状态未保存 · 等待浏览器存储';
 private rows:SimLog[]=[];private storage:Store|null=null;private listeners=new Set<()=>void>();
 getSnapshot=()=>this.rows;
 subscribe=(fn:()=>void)=>{this.listeners.add(fn);return ()=>{this.listeners.delete(fn);};};
 enablePersistence(storage:Store){this.storage=storage;try{const rows=JSON.parse(storage.getItem(STORAGE)??'[]');if(Array.isArray(rows)&&rows.every(r=>typeof r.key==='string'&&typeof r.message==='string'&&Number.isFinite(r.ts)&&Number.isFinite(r.barTime)))this.rows=rows.slice(-300);}catch{/* retain memory */}try{storage.setItem(STORAGE,JSON.stringify(this.rows));this.persistenceLabel='状态已保存';}catch{this.persistenceLabel='状态仅在内存 · 存储不可用';}}
 evaluate(key:string,barTime:number,ts:number,message:string){if(this.rows.some(r=>r.key===key&&r.barTime===barTime))return;this.append({key,barTime,ts,message});}
 append(row:SimLog){this.rows=[...this.rows,row].slice(-300);try{this.storage?.setItem(STORAGE,JSON.stringify(this.rows));}catch{this.persistenceLabel='状态仅在内存 · 存储不可用';}for(const fn of this.listeners)fn();}
}
export const simJournal=new SimJournal();
