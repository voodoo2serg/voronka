'use client';
import {useEffect,useState} from 'react';
import type {ApiFn,Row} from '../types';
export default function CourseLinksDesk({api,pid,course}:{api:ApiFn;pid:string;course:string}){
 const [data,setData]=useState<Row|null>(null),[error,setError]=useState('');
 useEffect(()=>{let active=true;setData(null);setError('');void api('/projects/'+encodeURIComponent(pid)+'/courses/'+encodeURIComponent(course)+'/links').then(r=>{if(active)setData(r)}).catch(e=>{if(active)setError(e.message)});return()=>{active=false}},[api,pid,course]);
 return <section aria-label="Связи курса"><h3>Курс, витрина и продажи</h3>{error&&<p className="error" role="alert">{error}</p>}{!data&&!error&&<p role="status">Загрузка…</p>}{data&&<>
 <article className="course-lesson-card"><h4>{data.title}</h4><p>{data.lms.available?(data.lms.active?'Курс LMS включён':'Курс LMS выключен'):data.lms.reason}</p>{data.lms.available&&<details><summary>Привязка к LMS</summary><dl><dt>Курс OpenOlat</dt><dd>{data.lms.openolat_course_id||'Не выбран'}</dd><dt>Группа OpenOlat</dt><dd>{data.lms.openolat_group_id||'Не выбрана'}</dd></dl></details>}<a href="https://lms.solo-pr.ru/" target="_blank" rel="noreferrer">Настройки курса в LMS ↗</a></article>
 <h4>Услуги этого курса</h4>{!data.services.length&&<p>Опубликованных услуг, связанных с этим курсом, пока нет.</p>}{data.services.map((s:Row)=><article className="course-lesson-card" key={s.revision_id}><b>{s.name}</b><p>{s.price_type==='fixed'&&typeof s.price_minor==='number'?new Intl.NumberFormat('ru-RU',{style:'currency',currency:s.currency}).format(s.price_minor/100):'Индивидуальная цена'} · редакция прайса {s.publication_version}</p><p>{s.site_course_id?'Программа витрины связана с курсом':'Программа витрины не выбрана в услуге'}</p></article>)}
 <div className="row"><a href={'/crm/?project='+encodeURIComponent(pid)+'#products'}>Настроить услуги и доступ</a><a href="https://cms.solo-pr.ru/admin" target="_blank" rel="noreferrer">Программа и описание на сайте ↗</a><a href="https://solo-pr.ru/services" target="_blank" rel="noreferrer">Публичные предложения ↗</a></div></>}
 </section>
}
