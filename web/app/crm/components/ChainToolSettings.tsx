'use client';
import {useEffect,useRef,useState} from 'react';
import type {ApiFn,Row} from '../types';

export function selectedSurvey(event:MessageEvent,popup:Window|null,selection:string,project:string){
 if(!popup||event.origin!=='https://cms.solo-pr.ru'||event.source!==popup)return null;
 const d=event.data;
 if(!d||d.type!=='solo-pr:survey-selected'||d.selection!==selection||d.project!==project||typeof d.url!=='string'||typeof d.id!=='string'||typeof d.revision!=='string')return null;
 try{const u=new URL(d.url);if(u.origin!=='https://solo-pr.ru'||u.username||u.password||!/^\/survey\/[a-f0-9]{32}$/.test(u.pathname)||u.search||u.hash)return null;}catch{return null;}
 return d as {url:string;id:string;revision:string;title:string};
}

export function ChainToolSettings({api,pid,nodeId,kind,config,onPatch,beforeLeave}:{api:ApiFn;pid:string;nodeId:string;kind:string;config:Row;onPatch:(value:Row)=>void;beforeLeave:()=>void}){
 const [catalog,setCatalog]=useState<Row|null>(null),[service,setService]=useState(''),[days,setDays]=useState(30),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const popup=useRef<Window|null>(null),selection=useRef(''),epoch=useRef(0),locked=useRef(false),patch=useRef(onPatch);patch.current=onPatch;
 useEffect(()=>{const listener=(event:MessageEvent)=>{const d=selectedSurvey(event,popup.current,selection.current,pid);if(!d)return;patch.current({survey_mode:'web',url:d.url,survey_id:d.id,survey_revision:d.revision});selection.current='';setError('');};window.addEventListener('message',listener);return()=>{epoch.current++;window.removeEventListener('message',listener);};},[pid,nodeId]);
 async function load(){const n=epoch.current;setError('');try{const d=await api('/projects/'+encodeURIComponent(pid)+'/catalog');if(n===epoch.current)setCatalog(d);}catch(e){if(n===epoch.current)setError((e as Error).message);}}
 useEffect(()=>{if(kind==='payment')void load();},[kind,pid]); // eslint-disable-line react-hooks/exhaustive-deps
 const publication=catalog?.publications?.find((p:Row)=>p.state==='active');
 const items=(publication?.payload?.items||[]).filter((i:Row)=>i.service.price_type==='fixed'&&i.service.price_minor>0);
 function editor(){beforeLeave();selection.current=crypto.randomUUID();const q=new URLSearchParams({project:pid,picker:'chain',selection:selection.current});popup.current=window.open('https://cms.solo-pr.ru/admin/surveys?'+q,'solo-pr-survey-picker','popup=yes,width=1100,height=820,resizable=yes,scrollbars=yes');if(!popup.current)setError('Разрешите новое окно для выбора опроса или откройте редактор по ссылке ниже и вставьте ссылку формы.');}
 async function createLink(){if(locked.current||!publication||!service)return;locked.current=true;setBusy(true);setError('');const n=epoch.current;try{const selected=items.find((i:Row)=>i.id===service);if(!selected)throw Error('Выберите опубликованную услугу');const result=await api('/projects/'+encodeURIComponent(pid)+'/catalog/links','POST',{revision_id:service,publication_id:publication.id,days,campaign_id:'chain-step:'+nodeId});if(n===epoch.current)patch.current({link_mode:'catalog',url:result.url,catalog_revision_id:service,catalog_publication_id:publication.id,payment_link_id:result.id,payment_link_expires_at:result.expires_at,payment_service_name:selected.service.name});}catch(e){if(n===epoch.current)setError((e as Error).message);}finally{locked.current=false;if(n===epoch.current)setBusy(false);}}
 const mode=kind==='survey'?String(config.survey_mode||'inline'):String(config.link_mode||'external');
 return <section className="panel" aria-label={kind==='survey'?'Настройка опроса':'Настройка оплаты'}>
 {kind==='survey'?<><label>Формат опроса<select aria-label="Формат опроса" value={mode} onChange={e=>onPatch({survey_mode:e.target.value})}><option value="inline">Один вопрос в Telegram</option><option value="web">Форма на сайте</option></select></label>
 {mode==='web'&&<><button type="button" onClick={editor}>Выбрать или создать форму</button><p><a href={'https://cms.solo-pr.ru/admin/surveys?project='+encodeURIComponent(pid)} target="_blank" rel="noreferrer" onClick={beforeLeave}>Открыть редактор опросов отдельно</a></p><label>Ссылка на форму<input type="url" aria-label="Ссылка на форму" value={String(config.url||'')} onChange={e=>onPatch({url:e.target.value,survey_id:undefined,survey_revision:undefined})} placeholder="https://solo-pr.ru/survey/…"/></label><p className="fine">В редакторе опубликуйте форму и нажмите «Использовать в цепочке». Шаг отправит ссылку; ответы появятся в «Опросы и ПРИЗМА».</p></>}
 {mode==='inline'&&<p className="fine">Вопрос и варианты ответа настраиваются ниже. Цепочка дождётся ответа в Telegram.</p>}</>:<>
 <label>Источник оплаты<select aria-label="Источник оплаты" value={mode} onChange={e=>onPatch({link_mode:e.target.value})}><option value="external">Готовая ссылка</option><option value="catalog">Услуга из прайса проекта</option></select></label>
 {mode==='catalog'&&<><button type="button" disabled={busy} onClick={()=>void load()}>Обновить услуги</button>{!catalog?<button type="button" onClick={()=>void load()}>Загрузить услуги</button>:catalog.enabled===false?<p>Каталог услуг выключен. Проверьте настройки каталога.</p>:!items.length?<p>В этом проекте нет опубликованных услуг с фиксированной ценой.</p>:<><label>Услуга<select aria-label="Услуга цепочки" value={service} onChange={e=>setService(e.target.value)}><option value="">Выберите услугу</option>{items.map((i:Row)=><option key={i.id} value={i.id}>{i.service.name} · {(i.service.price_minor/100).toLocaleString('ru-RU')} ₽</option>)}</select></label><label>Ссылка действует, дней<input type="number" min={1} max={90} value={days} onChange={e=>setDays(Number(e.target.value))}/></label><button type="button" disabled={busy||!service||!Number.isInteger(days)||days<1||days>90} onClick={()=>void createLink()}>{busy?'Создаём ссылку…':'Создать ссылку и добавить в шаг'}</button></>}</>}
 <p><a href={'/crm/?project='+encodeURIComponent(pid)+'#products'} target="_blank" rel="noreferrer" onClick={beforeLeave}>Открыть услуги и цены</a> · <a href={'/crm/?project='+encodeURIComponent(pid)+'#payments'} target="_blank" rel="noreferrer" onClick={beforeLeave}>Настроить приём оплаты</a></p>
 <label>Ссылка на оплату<input type="url" aria-label="Ссылка на оплату" readOnly={mode==='catalog'} value={String(config.url||'')} onChange={e=>onPatch({url:e.target.value})} placeholder="https://"/></label>
 {mode==='catalog'&&config.payment_service_name&&<p>В шаге: {config.payment_service_name}{config.payment_link_expires_at?' · ссылка до '+new Date(config.payment_link_expires_at).toLocaleDateString('ru-RU'):''}</p>}
 <p className="fine">Цена и условия берутся из опубликованной услуги. Шаг отправляет ссылку, создание ссылки не списывает деньги и не ожидает оплаты.</p>
 </>}
 {config.url&&(kind!=='survey'||mode==='web')&&<a href={String(config.url).startsWith('https://')?String(config.url):undefined} target="_blank" rel="noreferrer">Открыть ссылку участника</a>}
 {error&&<p role="alert" className="notice error">{error}</p>}
 </section>;
}
