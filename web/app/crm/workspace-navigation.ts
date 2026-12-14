export const workspaceGroups = [
  {id:'projects',label:'Проекты',start:'home',sections:['home','overview','tasks','deals','analytics']},
  {id:'people',label:'Люди',start:'contacts',sections:['contacts','imports']},
  {id:'communication',label:'Общение',start:'activity',sections:['activity','inbox','campaigns','chains','research']},
  {id:'materials',label:'Материалы',start:'media',sections:['media','texts']},
  {id:'learning',label:'Обучение',start:'learning',sections:['learning','readiness']},
  {id:'sales',label:'Продажи',start:'orders',sections:['orders','products','codes','payments']},
  {id:'configuration',label:'Настройки',start:'workspace-settings',sections:['workspace-settings','connections','settings','backups','privacy']},
] as const;
export const workspaceSectionLabels:Record<string,string>={home:'Проекты',overview:'Обзор проекта',tasks:'Задачи',deals:'Сделки',analytics:'Показатели',contacts:'Люди',imports:'Импорт',activity:'Входящие',inbox:'Диалоги',campaigns:'Кампании',chains:'Цепочки',research:'Опросы и ПРИЗМА',media:'Медиатека',texts:'Холст текстов',learning:'Курсы',readiness:'Подготовка курса',orders:'Заказы и оплаты',products:'Услуги и цены',codes:'Коды и приглашения',payments:'Подключения оплаты','workspace-settings':'Рабочее место',connections:'Подключения',settings:'Пользователи и права',backups:'Резервные копии',privacy:'Запросы по данным'};
export function workspaceGroup(section:string){return workspaceGroups.find(g=>(g.sections as readonly string[]).includes(section))||workspaceGroups[0];}
export function staffSectionAllowed(section:string,role:string){return !['codes','payments','settings','backups','privacy'].includes(section)||role==='owner';}
export function workspaceLocation(project:string,section:string,search:string,hash:string){
 const q=new URLSearchParams(search);if(project)q.set('project',project);else q.delete('project');
 q.delete('section');
 return (q.size?'?'+q.toString():'')+(hash||'#'+section);
}
