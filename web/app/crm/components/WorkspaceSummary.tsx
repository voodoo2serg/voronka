'use client';
import {useEffect,useState} from 'react';
import type {Row} from '../types';
type Props={api:(path:string)=>Promise<any>;pid:string;onNavigate:(section:string,filter?:string)=>void};
export function WorkspaceSummary({api,pid,onNavigate}:Props){
 const [data,setData]=useState<Row|null>(null),[failed,setFailed]=useState(false),[media,setMedia]=useState<number|null>(null);
 useEffect(()=>{let active=true;setMedia(null);if(pid)void api('/projects/'+encodeURIComponent(pid)+'/media-stats').then(r=>{if(active)setMedia(r.text_total);}).catch(()=>undefined);return()=>{active=false;};},[pid]);
 useEffect(()=>{let active=true;setData(null);setFailed(false);const load=()=>api('/workspace/summary?project_id='+encodeURIComponent(pid)).then(r=>{if(active){setData(r);setFailed(false);}}).catch(()=>{if(active)setFailed(true);});void load();const timer=setInterval(()=>{if(!document.hidden)void load();},30000);return()=>{active=false;clearInterval(timer);};},[pid]);
 const counters=[['Люди',data?.people,'contacts',''],['Новые за 24 часа',data?.new_events_24h,'activity','day'],['Нужен ответ',data?.needs_reply,'activity','reply']];
 return <section className="workspace-summary" aria-label="Сводка проекта" aria-busy={!data&&!failed}>{counters.map(([label,value,target,filter])=><button type="button" key={label as string} disabled={!data} onClick={()=>onNavigate(String(target),String(filter))}><strong>{typeof value==='number'?value:'—'}</strong><span>{String(label)}</span></button>)}<button type="button" onClick={()=>onNavigate('media')}><strong>{media===null?'—':media}</strong><span>{pid?'Медиатексты':'Медиатексты — выберите проект'}</span></button>{failed&&<span role="status">Сводка временно недоступна</span>}</section>;
}
