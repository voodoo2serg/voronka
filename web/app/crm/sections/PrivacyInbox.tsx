'use client';
import {useEffect,useRef,useState} from 'react';
import type {ApiFn,Row} from '../types';

const states:Record<string,string>={pending_review:'Ожидает решения',revoked:'Отзыв подтверждён',retained:'Данные сохранены'};
const when=(value:number)=>new Date(value*1000).toLocaleString('ru-RU');

export default function PrivacyInbox({api,pid,projects}:{api:ApiFn;pid:string;projects:Row[]}){
 const [items,setItems]=useState<Row[]>([]),[project,setProject]=useState(pid),[filter,setFilter]=useState('all');
 const [error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
 const [invites,setInvites]=useState<Record<string,Row>>({}),[reviewed,setReviewed]=useState<Record<string,boolean>>({});
 const keys=useRef<Record<string,string>>({});
 async function load(){const r=await api('/integrations/privacy-requests?state=all');setItems(r.items||[])}
 useEffect(()=>{void load().catch(e=>setError(e.message));const timer=setInterval(()=>void load().catch(()=>{}),10000);return()=>clearInterval(timer)},[]); // eslint-disable-line react-hooks/exhaustive-deps
 async function act(fn:()=>Promise<void>){if(busy)return;setBusy(true);setError('');setNotice('');try{await fn()}catch(e){setError((e as Error).message)}finally{setBusy(false)}}
 function projectName(id:string){return projects.find(p=>(p.id||p.project_id)===id)?.name||'Выбранный проект'}
 return <section className="panel privacy-inbox"><style>{`.privacy-inbox article{border:1px solid #d6cec0;border-radius:12px;padding:16px;margin:16px 0;min-width:0}.privacy-inbox label{display:block;margin:10px 0}.privacy-inbox input:not([type=checkbox]),.privacy-inbox select{width:100%;max-width:640px;box-sizing:border-box;padding:10px}.privacy-inbox .privacy-actions{display:flex;flex-wrap:wrap;gap:8px}.privacy-inbox p{overflow-wrap:anywhere}.privacy-inbox details{margin:12px 0}@media(max-width:700px){.privacy-inbox .privacy-actions button{width:100%}}`}</style>
 <h2>Запросы по персональным данным</h2>{error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
 <label>Показать<select value={filter} onChange={e=>setFilter(e.target.value)}><option value="all">Все запросы</option>{Object.entries(states).map(([v,n])=><option key={v} value={v}>{n}</option>)}</select></label>
 <label>Проект нового обращения<select aria-label="Проект нового обращения" value={project} onChange={e=>{setProject(e.target.value);keys.current={}}}><option value="">Выберите проект</option>{projects.map(p=><option key={p.id||p.project_id} value={p.id||p.project_id}>{p.name}</option>)}</select></label>
 <button disabled={busy} onClick={()=>void act(load)}>Обновить запросы</button>
 {!items.length&&<p>Запросов пока нет.</p>}
 {items.filter(r=>filter==='all'||r.state===filter).map(row=>{const data=row.payload?.data||row.payload||{},email=data.email||'';return <article key={row.id}>
 <h3>{email||'Запрос без адреса'}</h3><p>{states[row.state]||'Нужно проверить'}</p>
 {row.state==='pending_review'&&<div className="privacy-actions"><button disabled={busy} onClick={()=>{if(window.confirm('Подтвердить отзыв согласий и остановить старые сообщения?'))void act(async()=>{await api('/integrations/privacy-requests/'+row.id+'/decision','POST',{decision:'revoke'});await load()})}}>Подтвердить отзыв</button><button disabled={busy} onClick={()=>{if(window.confirm('Сохранить данные по этому запросу?'))void act(async()=>{await api('/integrations/privacy-requests/'+row.id+'/decision','POST',{decision:'retain'});await load()})}}>Сохранить данные</button></div>}
 {row.state==='revoked'&&<><p>Новое обращение возможно после нового подтверждения адреса и согласия. Старый отзыв сохранится.</p>
 <button disabled={busy||!project||!email} onClick={()=>void act(async()=>{keys.current[row.id]||=crypto.randomUUID();try{const r=await api('/integrations/privacy-requests/'+row.id+'/reconsent-invites','POST',{project_id:project,email,request_key:keys.current[row.id]});setInvites(v=>({...v,[row.id]:r}));setNotice('Приглашение подготовлено. Сообщения не отправлялись.')}catch(e){delete keys.current[row.id];throw e}})}>Подготовить приглашение</button>
 {!email&&<p>В запросе нет адреса для приглашения.</p>}
 {invites[row.id]&&<div><label>Ссылка на подтверждение<input readOnly value={invites[row.id].invite_url}/></label><p>Действует до {when(invites[row.id].expires_at)}. Передайте ссылку человеку. Письмо отправится только после его действия на сайте.</p><button disabled={busy} onClick={()=>void act(async()=>{await navigator.clipboard.writeText(invites[row.id].invite_url);setNotice('Ссылка скопирована')})}>Скопировать приглашение</button></div>}
 {(row.reconsents||[]).map((review:Row)=><section key={review.id} aria-label="Новое подтверждение"><h4>{review.state==='approved'?'Новое обращение создано':review.state==='needs_new_invite'?'Нужно новое приглашение':'Адрес и новое согласие подтверждены'}</h4>
 <p>Проект: {projectName(review.project_id)}</p><p>Адрес подтверждён: {when(review.verified_at)}<br/>Согласие получено: {when(review.consented_at)}</p>
 <details><summary>Новое согласие</summary><p>{review.consent_text}</p></details>
 {review.state==='pending_review'&&<><p>Решение доступно до {when(review.expires_at)}. Рассылки не разрешаются.</p><label><input type="checkbox" checked={!!reviewed[review.id]} onChange={e=>setReviewed(v=>({...v,[review.id]:e.target.checked}))}/> Проверил новое согласие и проект</label><button disabled={busy||!reviewed[review.id]} onClick={()=>void act(async()=>{await api('/integrations/privacy-requests/'+row.id+'/reconsents/'+review.id+'/approve','POST',{});setNotice('Новое обращение создано. Старые сообщения не возобновлялись.');await load()})}>Разрешить новое обращение</button></>}
 {review.state==='approved'&&review.result&&<a href={'/crm/?project='+encodeURIComponent(review.project_id)+'#contacts?person='+encodeURIComponent(review.result.person_id)}>Открыть нового клиента</a>}
 </section>)}
 {!row.reconsents?.length&&invites[row.id]&&<p>Ожидаем подтверждения адреса и нового согласия.</p>}</>}
 </article>})}
 </section>
}
