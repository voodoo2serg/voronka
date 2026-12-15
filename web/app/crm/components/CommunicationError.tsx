'use client';
import {CrmApiError} from '../api';

export function asError(value:unknown):Error {
 return value instanceof Error?value:new Error('Не удалось загрузить общение. Повторите попытку.');
}

export function CommunicationError({error,onRetry}:{error:Error;onRetry:()=>void}) {
 const needsLogin=error instanceof CrmApiError&&error.status===401;
 return <div role="alert" className="notice error">
  <p>{needsLogin?'Сеанс входа завершён. Войдите снова — открывать Telegram для работы с общением не нужно.':error.message}</p>
  <div className="row">
   {needsLogin?<a className="primary" href="/api/crm/oidc/login?return_to=%2Fcrm%2F" onClick={()=>{try{sessionStorage.setItem('crm-return-hash',window.location.hash||'#activity')}catch{}}}>Войти в рабочее место</a>:<button type="button" onClick={onRetry}>Повторить загрузку</button>}
   <a href="/crm/#connections">Подключить Telegram</a>
  </div>
 </div>;
}
