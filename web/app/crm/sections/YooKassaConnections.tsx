'use client';
import {useEffect,useState} from 'react';
import type {ApiFn,Row} from '../types';
const names:Record<string,string>={ready:'Приём подтверждён',error:'Проверка не пройдена',unchecked:'Ещё не проверено',authenticated:'Ключ принят; выплаты не проверялись',disabled:'Приём ещё не разрешён ЮKassa'};
export default function YooKassaConnections({api,pid}:{api:ApiFn;pid:string}){
 const [items,setItems]=useState<Row[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState(''),[open,setOpen]=useState(false);
 const [form,setForm]=useState({label:'',shop_id:'',secret_key:'',purpose:'acceptance'});
 async function load(){if(!pid)return;await api('/payment-providers/yookassa/connections/import-current','POST',{project_id:pid});const r=await api('/payment-providers/yookassa/connections');setItems(r.items)}
 async function act(fn:()=>Promise<void>){if(busy)return;setBusy(true);setError('');try{await fn()}catch(e){setError((e as Error).message)}finally{setBusy(false)}}
 useEffect(()=>{let cancelled=false;void (async()=>{if(!pid)return;await api('/payment-providers/yookassa/connections/import-current','POST',{project_id:pid});const r=await api('/payment-providers/yookassa/connections');if(!cancelled)setItems(r.items)})().catch(e=>{if(!cancelled)setError(e.message)});return()=>{cancelled=true}},[pid]); // eslint-disable-line react-hooks/exhaustive-deps
 async function check(id:string){await act(async()=>{await api('/payment-providers/yookassa/connections/'+id+'/check','POST');await load()})}
 return <section className="panel" aria-label="Текущие подключения ЮKassa">
 <style>{'.yk-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr));gap:12px}.yk-card{border:1px solid #ded8ce;border-radius:12px;padding:16px;min-width:0;overflow-wrap:anywhere;background:#fffaf3}.yk-card .yk-state{padding:8px;border-radius:7px;background:#f2e7c8}.yk-card .yk-state.good{background:#e6f1e8;color:#28573b}.yk-card .yk-state.bad{background:#ffebe7;color:#922f26}.yk-card button{white-space:normal;max-width:100%}.yk-actions{display:flex;gap:8px;flex-wrap:wrap}.yk-create{margin-top:18px;padding:16px;background:#fdf5e6;border-radius:12px}.yk-create input,.yk-create select{max-width:100%}'} </style>
 <h2>Текущие подключения ЮKassa</h2>
 <p>Каждый магазин или шлюз хранится отдельной карточкой. Добавление нового не удаляет прежний ID и API-ключ.</p>
 <p className="fine">Владелец видит подключения всех проектов. Сейчас один текущий магазин обслуживает новые оплаты всей системы. Сохранённое подключение выплат не используется для приёма.</p>
 {error&&<p role="alert" className="error">{error}</p>}{notice&&<p role="status" className="notice">{notice}</p>}
 <div className="yk-list">{items.map(r=><article className="yk-card" key={r.id}>
 <h3>{r.label}</h3><p><b>{r.purpose==='payouts'?'Выплаты':r.purpose==='acceptance'?'Приём платежей':'Назначение не уточнено'}</b> · {r.purpose==='payouts'?'AgentID':'Shop ID'}: {r.shop_id}</p>
 <p>API-ключ: {r.has_secret?r.key_mask:'не задан'}{r.current&&<> · <b>Используется для приёма</b></>}</p>
 <p className={'yk-state '+(r.check.state==='ready'&&r.active?'good':r.check.state==='error'?'bad':'')}>{names[r.check.state]||r.check.state}{typeof r.check.test==='boolean'&&<> · {r.check.test?'Тестовый':'Рабочий'}</>}</p>
 {r.check.checked_at&&<p className="fine">Проверено: {new Date(r.check.checked_at).toLocaleString('ru-RU')}. {r.check.note}</p>}
 <div className="yk-actions"><button type="button" disabled={busy} onClick={()=>void check(r.id)}>Проверить подключение {r.shop_id}</button>
 {!r.current&&r.active&&r.purpose==='acceptance'&&<button type="button" disabled={busy} onClick={()=>{if(window.confirm('Выбрать магазин '+r.shop_id+' для новых оплат всей системы? Прежний сохранится. После смены создание платежей будет выключено до проверки кассовых настроек.'))void act(async()=>{const result=await api('/payment-providers/yookassa/connections/'+r.id+'/activate','POST',{confirmed:true});setNotice(result.note);await load()})}}>Выбрать для приёма</button>}</div>
 </article>)}</div>
 {!items.length&&<p>Сохранённых подключений пока нет.</p>}
 <div className="yk-actions" style={{marginTop:16}}><button type="button" disabled={busy} onClick={()=>{setOpen(!open);setForm({label:'',shop_id:'',secret_key:'',purpose:'acceptance'})}}>Добавить подключение ЮKassa</button><button type="button" disabled={busy} onClick={()=>void act(load)}>Обновить список подключений</button><a href="/crm/help/course-launch#payments" target="_blank" rel="noreferrer">? Как настроить подключения</a></div>
 {open&&<form className="yk-create" onSubmit={e=>{e.preventDefault();void act(async()=>{await api('/payment-providers/yookassa/connections','POST',{...form,project_id:pid});setForm({label:'',shop_id:'',secret_key:'',purpose:'acceptance'});setOpen(false);setNotice('Новое подключение сохранено отдельно. Текущий магазин не переключён. Проверьте новую карточку.');await load()})}}>
 <label>Название подключения<input required maxLength={200} value={form.label} onChange={e=>setForm({...form,label:e.target.value})} placeholder="Например, основной магазин курса"/></label>
 <label>Назначение подключения<select value={form.purpose} onChange={e=>setForm({...form,purpose:e.target.value})}><option value="acceptance">Приём платежей</option><option value="payouts">Выплаты</option></select></label>
 <label>Shop ID или AgentID<input required inputMode="numeric" pattern="[0-9]+" value={form.shop_id} onChange={e=>setForm({...form,shop_id:e.target.value})}/></label>
 <label>API-ключ нового подключения<input required type="password" autoComplete="new-password" value={form.secret_key} onChange={e=>setForm({...form,secret_key:e.target.value})}/></label>
 <p className="fine">Используйте ID и ключ одной пары из нужного раздела кабинета ЮKassa. Ключ хранится зашифрованным и повторно не показывается. Проверка не создаёт платежи или выплаты.</p>
 <button disabled={busy} className="primary">Сохранить отдельное подключение</button>
 </form>}
 </section>
}
