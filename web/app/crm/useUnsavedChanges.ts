'use client';
import {useEffect} from 'react';
export function mayNavigate(){return window.dispatchEvent(new Event('crm:navigation-request',{cancelable:true}));}
export function useUnsavedChanges(dirty:boolean){
 useEffect(()=>{
  if(!dirty)return;
  const navigate=(event:Event)=>{if(!window.confirm('Оставить несохранённые изменения?'))event.preventDefault()};
  const unload=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue=''};
  window.addEventListener('crm:navigation-request',navigate);window.addEventListener('beforeunload',unload);
  return()=>{window.removeEventListener('crm:navigation-request',navigate);window.removeEventListener('beforeunload',unload)};
 },[dirty]);
}
