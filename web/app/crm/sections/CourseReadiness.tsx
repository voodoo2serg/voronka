'use client';
import {useEffect,useState} from 'react';
import type {ApiFn,Row} from '../types';
const names:Record<string,string>={ready:'Проверено',missing:'Нужно заполнить',unverified:'Нужно проверить',not_required:'Не требуется'};
export default function CourseReadiness({api,pid,isOwner}:{api:ApiFn;pid:string;isOwner:boolean}){
 const [data,setData]=useState<Row|null>(null),[preview,setPreview]=useState<Row|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 async function load(){setData(await api('/projects/'+pid+'/launch-readiness'))}
 useEffect(()=>{setPreview(null);setData(null);if(pid)void load().catch(e=>setError(e.message))},[pid]); // eslint-disable-line react-hooks/exhaustive-deps
 async function act(fn:()=>Promise<void>){setBusy(true);setError('');try{await fn()}catch(e){setError((e as Error).message)}finally{setBusy(false)}}
 if(!pid)return <p>Выберите проект.</p>;
 return <section className="panel"><h2>Готовность курса</h2>{error&&<p role="alert">{error}</p>}{data&&<><p>Запуск ещё требует проверок.</p><ul className="readiness-list">{data.steps.map((s:Row)=><li key={s.key}><span>{s.label} — {names[s.state]}</span><a href={s.href}>Открыть</a></li>)}</ul></>}{isOwner&&<button disabled={busy} onClick={()=>void act(async()=>setPreview(await api('/projects/'+pid+'/launch/bootstrap','POST',{operation:'preview'})))}>Подготовить четыре услуги</button>}{preview&&<><p>Будут созданы только недостающие черновики. Публикация и отправка писем не запускаются.</p><ul>{preview.items.map((i:Row)=><li key={i.key}>{i.service.name} — {(i.service.price_minor/100).toLocaleString('ru-RU')} ₽{i.key==='flagship'?' · четыре платежа по 45 000 ₽':''}</li>)}</ul><a href={preview.source.url} target="_blank" rel="noreferrer">Исходная оферта</a><button disabled={busy||!preview.items.length} onClick={()=>void act(async()=>{await api('/projects/'+pid+'/launch/bootstrap','POST',{operation:'commit',source_hash:preview.source_hash});setPreview(null);await load()})}>Создать черновики</button></>}<p><a href="/crm/help/course-launch/">Порядок проверки запуска</a></p></section>
}
