const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
module.exports=async function chainToolsBrowser(){
 const {build}=require(process.env.R2_ESBUILD_MODULE||'esbuild'),{chromium}=require(process.env.R2_PLAYWRIGHT_MODULE||'@playwright/test');
 const root=fs.realpathSync(path.resolve(__dirname,'..')),site=process.env.CHAIN_SURVEY_EDITOR_SOURCE||'',tmp=fs.mkdtempSync(path.join(root,'.chain-tools-'));let browser;
 const content={title:'Форма обратной связи',description:'',contactMode:'none',thankYou:'Спасибо',questions:[{id:'q',title:'Ваши пожелания',description:'',kind:'short',required:true,options:[],min:0,max:10}]};
 let surveys=[{id:'survey-1',code:'a'.repeat(32),projectId:'p',content,draftVersion:1,revision:'revision-1',enabled:true,responses:0}],chain={id:'chain-1',project_id:'p',name:'Тестовая цепочка',revision:1,state:'draft',nodes:[{id:'s',kind:'survey',title:'Опрос',config:{}},{id:'pay',kind:'payment',title:'Оплата',config:{link_mode:'catalog'}}]};
 const calls=[],failures=[];
 try{
 const alias={react:path.join(root,'node_modules/react'),'react-dom':path.join(root,'node_modules/react-dom')};
 const fixture=`import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import {ActionConstructorSection} from './app/crm/sections/ActionConstructorSection';import {createCrmApi} from './app/crm/api';import './app/globals.css';import './app/crm/workspace.css';function App(){const [busy,setBusy]=useState(false);const api=React.useMemo(()=>createCrmApi(()=>'',()=>{}),[]);return <ActionConstructorSection api={api} pid="p" busy={busy} onNotice={()=>{}} onBusy={async f=>{setBusy(true);try{await f()}finally{setBusy(false)}}}/>};createRoot(document.getElementById('root')).render(<App/>);`;
 await build({stdin:{contents:fixture,resolveDir:root,loader:'tsx'},bundle:true,platform:'browser',format:'iife',jsx:'automatic',define:{'process.env':'{}'},outfile:path.join(tmp,'crm.js')});
 if(site){
 await build({stdin:{contents:`import React from 'react';import {createRoot} from 'react-dom/client';import Editor from '${path.join(site,'src/features/surveys/SurveyEditor.tsx').replaceAll('\\','/')}';createRoot(document.getElementById('root')).render(<Editor/>);`,resolveDir:root,loader:'tsx'},bundle:true,platform:'browser',format:'iife',jsx:'automatic',alias,define:{'process.env':'{}'},outfile:path.join(tmp,'survey.js')});
 }else{
  // The CRM repository tests the external CMS protocol without requiring a sibling checkout.
  fs.writeFileSync(path.join(tmp,'survey.js'),`document.getElementById('root').innerHTML='<h1>Опросы</h1><button>Форма обратной связи</button><button id="pick">Использовать в цепочке</button>';document.getElementById('pick').onclick=()=>opener.postMessage({type:'solo-pr:survey-selected',selection:new URLSearchParams(location.search).get('selection'),project:'p',id:'survey-1',revision:'revision-1',url:'https://solo-pr.ru/survey/'+'a'.repeat(32)},'https://crm.solo-pr.ru');`);fs.writeFileSync(path.join(tmp,'survey.css'),'');
 }

 browser=await chromium.launch({headless:true,...process.env.R2_CHROME_PATH?{executablePath:process.env.R2_CHROME_PATH}:{}});
 const context=await browser.newContext({viewport:{width:1440,height:1000}});
 await context.route('**/*',async route=>{
  const request=route.request(),u=new URL(request.url());
  if(!['https://crm.solo-pr.ru','https://cms.solo-pr.ru'].includes(u.origin))return route.abort();
  const send=(data,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(data)});
  if(u.pathname.endsWith('.js')||u.pathname.endsWith('.css')){const name=path.basename(u.pathname);if(!['crm.js','crm.css','survey.js','survey.css'].includes(name))return route.abort();return route.fulfill({contentType:name.endsWith('css')?'text/css':'text/javascript',body:fs.readFileSync(path.join(tmp,name))});}
  const body=request.postData()?JSON.parse(request.postData()):null;calls.push({path:u.pathname,method:request.method(),body});
  if(u.pathname==='/api/surveys/manage'){
   if(request.method()==='POST'){surveys.push({id:'survey-new',code:'b'.repeat(32),projectId:body.projectId,content:{...content,title:'Новый опрос'},draftVersion:1,revision:null,enabled:false,responses:0});return send({id:'survey-new'});}
   if(request.method()==='PUT'){const item=surveys.find(i=>i.id===body.id);Object.assign(item,{content:body.content,draftVersion:item.draftVersion+1,enabled:body.enabled,...body.publish?{revision:'revision-new'}:{}});return send({});}
   return send({items:surveys,projects:[{id:'p',name:'Праздник и юбилей'}],origin:'https://solo-pr.ru'});
  }
  if(u.pathname==='/api/crm/constructor/meta')return send({node_kinds:[{id:'survey',label:'Опрос'},{id:'payment',label:'Оплата'}],kinds:[],vault_email:[],vault_messaging:[],vault_payment:[],delivery_connections:[]});
  if(u.pathname==='/api/crm/projects/p/action-chains')return send({items:[chain],base_chain:null});
  if(u.pathname==='/api/crm/action-chains/chain-1'&&request.method()==='PATCH'){chain={...chain,...body,revision:chain.revision+1};return send(chain);}
  if(u.pathname==='/api/crm/projects/p/catalog')return send({enabled:true,publications:[{id:'pub-1',state:'active',payload:{items:[{id:'rev-1',service:{name:'Билет на курс',price_type:'fixed',price_minor:199000}}]}}]});
  if(u.pathname==='/api/crm/projects/p/catalog/links')return send({id:'link-1',url:'https://solo-pr.ru/pay/synthetic-link',expires_at:'2030-01-01T00:00:00Z'});
  if(u.pathname.startsWith('/api/'))return send({items:[]});
  const name=u.pathname==='/admin/surveys'?'survey':'crm';return route.fulfill({contentType:'text/html; charset=utf-8',body:`<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/${name}.css"><div id="root"></div><script src="/${name}.js"></script>`});
 });
 const page=await context.newPage();page.on('pageerror',e=>failures.push(e.message));await page.goto('https://crm.solo-pr.ru/crm/?project=p#chains');
 await page.getByRole('button',{name:/Тестовая цепочка/}).click();await page.getByLabel('Формат опроса',{exact:true}).selectOption('web');
 const popupPromise=page.waitForEvent('popup');await page.getByRole('button',{name:'Выбрать или создать форму',exact:true}).click();const popup=await popupPromise;popup.on('pageerror',e=>failures.push(e.message));
 await popup.getByRole('heading',{name:'Опросы',exact:true}).waitFor();await popup.getByRole('button',{name:/Форма обратной связи/}).click();
 await popup.evaluate(()=>window.opener.postMessage({type:'solo-pr:survey-selected',selection:'wrong-nonce',project:'p',id:'evil',revision:'r',url:'https://solo-pr.ru/survey/'+'f'.repeat(32)},'https://crm.solo-pr.ru'));
 assert.equal(await page.getByLabel('Ссылка на форму',{exact:true}).inputValue(),'','Wrong nonce must not attach a form');
 await popup.getByRole('button',{name:'Использовать в цепочке',exact:true}).click();await page.waitForFunction(()=>document.querySelector('[aria-label="Ссылка на форму"]')?.value.endsWith('a'.repeat(32)));
 if(site){
 // New custom form through the same actual editor; draft cannot be used before publish.
 await popup.getByRole('button',{name:'Пустой опрос',exact:true}).click();await popup.waitForFunction(()=>[...document.querySelectorAll('label')].find(l=>l.textContent.startsWith('Название'))?.querySelector('input')?.value==='Новый опрос');await popup.getByLabel('Название',{exact:true}).fill('Авторский опрос');assert.equal(await popup.getByRole('button',{name:'Использовать в цепочке',exact:true}).isDisabled(),true);
 await popup.getByRole('button',{name:'Опубликовать',exact:true}).click();await popup.getByRole('status').filter({hasText:'Опубликовано.'}).waitFor();
 // Start a fresh selection so an old popup cannot replay a consumed choice.
 await page.getByRole('button',{name:'Выбрать или создать форму',exact:true}).click();await popup.waitForURL(/selection=/);await popup.getByRole('button',{name:/Авторский опрос/}).click();await popup.getByRole('button',{name:'Использовать в цепочке',exact:true}).click();await page.waitForFunction(()=>document.querySelector('[aria-label="Ссылка на форме"], [aria-label="Ссылка на форму"]')?.value.endsWith('b'.repeat(32)));
 }
 await page.getByRole('button',{name:'Настроить оплату',exact:true}).click();await page.getByLabel('Услуга цепочки',{exact:true}).selectOption('rev-1');await page.getByRole('button',{name:'Создать ссылку и добавить в шаг',exact:true}).click();await page.waitForFunction(()=>document.querySelector('[aria-label="Ссылка на оплату"]')?.value==='https://solo-pr.ru/pay/synthetic-link');
 assert.equal(calls.filter(c=>c.path.endsWith('/catalog/links')).length,1);assert.equal(calls.find(c=>c.path.endsWith('/catalog/links')).body.revision_id,'rev-1');
 await page.getByRole('button',{name:'Сохранить',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('.constructor-actions button')?.disabled);await page.reload();await page.getByLabel('Ссылка на оплату',{exact:true}).waitFor();assert.equal(await page.getByLabel('Ссылка на оплату',{exact:true}).inputValue(),'https://solo-pr.ru/pay/synthetic-link');
 assert.equal(chain.nodes[0].config.survey_mode,'web');assert.equal(chain.nodes[0].config.url,'https://solo-pr.ru/survey/'+(site?'b':'a').repeat(32));assert.equal(chain.nodes[1].config.payment_link_id,'link-1');
 await page.setViewportSize({width:390,height:900});await page.getByRole('button',{name:'Настроить опрос',exact:true}).click();await page.getByLabel('Формат опроса',{exact:true}).selectOption('inline');await page.getByLabel('Вопрос в Telegram',{exact:true}).fill('Какую тему выбрать?');await page.getByLabel('Варианты ответа, по одному на строке',{exact:true}).fill('Курс\nКонсультация');
 assert.deepEqual(failures,[]);console.log(site?'Chain tools browser passed: real CRM + CMS editors, form creation/publication/selection, nonce check, payment link, save/reload, mobile; no production requests.':'Chain tools browser passed: actual CRM editor + external picker protocol, nonce check, payment link, save/reload, mobile; no production requests.');
 }finally{await browser?.close();const resolved=fs.realpathSync(tmp);assert.ok(resolved.startsWith(root+path.sep)&&path.basename(resolved).startsWith('.chain-tools-'));fs.rmSync(resolved,{recursive:true,force:true});}
};
if(require.main===module)module.exports().catch(e=>{console.error(e);process.exitCode=1;});
