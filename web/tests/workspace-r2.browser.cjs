/* Isolated UI contract: no production connections, accounts, mail or payments. */
const fs=require('node:fs'),path=require('node:path'),http=require('node:http'),assert=require('node:assert/strict');
const {build}=require(process.env.R2_ESBUILD_MODULE||'esbuild');
const root=fs.realpathSync(path.resolve(__dirname,'..')),tmp=fs.mkdtempSync(path.join(root,'.workspace-browser-'));
const output=process.env.R2_QA_OUTPUT||tmp;fs.mkdirSync(output,{recursive:true});
const projects=[{id:'p',name:'Практикум Соло-PR'},{id:'other',name:'Исследование рынка'}];
const person={id:'profile-1',key:'person-1',person_id:'person-1',name:'Мария Иванова',email:'learner@example.invalid',project_id:'p',project_name:projects[0].name,revision:1,source:'solo_pr',memberships:[{id:'profile-1',revision:1,project_id:'p',project_name:projects[0].name}],channels:[{channel:'email',verified:true}],consents:[{channel:'email',purpose:'marketing',status:'granted'}]};
const config={revision:1,value:{columns:[['new','Новые'],['reply','Нужен ответ'],['working','В работе'],['waiting','Ждём человека'],['done','Завершено']].map(([id,name])=>({id,name})),colors:{communication:'#934733',technical:'#4B5D6C'},reopen_on_inbound:true}};
let preferences={revision:0,value:{theme:'cream',dashboard:true,assistant:'overlay',project_id:'',section:'home'}};
const calls=[],failures=[];let server,browser;
(async()=>{try{
 const fixture="import React from 'react';import {createRoot} from 'react-dom/client';import Workspace from './app/crm/Workspace';import Copilot from './app/components/Copilot';import './app/globals.css';import './app/styles/staff-chrome.css';createRoot(document.getElementById('root')).render(<><Workspace/><Copilot/></>);";
 await build({stdin:{contents:fixture,resolveDir:root,loader:'tsx'},bundle:true,platform:'browser',format:'iife',jsx:'automatic',define:{'process.env':'{}'},outfile:path.join(tmp,'app.js')});
 server=http.createServer(async(req,res)=>{
  const u=new URL(req.url,'http://fixture.invalid');res.setHeader('cache-control','no-store');
  if(u.pathname==='/app.js'||u.pathname==='/app.css'){res.setHeader('content-type',u.pathname.endsWith('.css')?'text/css':'text/javascript');res.end(fs.readFileSync(path.join(tmp,u.pathname.slice(1))));return;}
  if(u.pathname==='/api/crm/ai/widget.js'){res.setHeader('content-type','text/javascript');res.end(fs.readFileSync(path.join(root,'../app/copilot.js')));return;}
  if(u.pathname==='/__fixture/state'){res.setHeader('content-type','application/json');res.end(JSON.stringify({calls,preferences,failures}));return;}
  if(u.pathname.startsWith('/api/')){
   let raw='';for await(const chunk of req)raw+=chunk;const body=raw?JSON.parse(raw):null;calls.push({path:u.pathname,query:u.search,method:req.method,body});
   const send=(value,status=200)=>{res.statusCode=status;res.setHeader('content-type','application/json');res.end(JSON.stringify(value));};
   const p=u.pathname.replace('/api/crm','');
   if(p==='/me')return send({id:123,name:'Тестовый сотрудник',role:'owner',projects,stages:{new:'Новая'},product_kinds:{course:'Курс'}});
   if(p==='/home/projects')return send({items:projects});
   if(p==='/workspace/preferences'){
    if(req.method==='PUT'){if(body.revision!==preferences.revision)return send({detail:'Настройки изменились'},409);const {revision,...value}=body;preferences={revision:revision+1,value};}
    return send(preferences);
   }
   if(p==='/workspace/summary')return send({people:17,new_events_24h:3,needs_reply:2,people_needing_reply:1});
   if(p==='/workspace/people')return send({total:1,items:[person]});
   if(p==='/workspace/people/membership')return send({changed:1,history_preserved:true});
   if(p==='/ai/meta')return send({enabled:true,csrf:'synthetic-fixture-only',scopes:[{id:'p',name:projects[0].name}],capabilities:[]});
   if(p==='/ai/request'){
    if(body.action==='workspace')return send({model:'llama3.2:3b',data_class:'production',external_enabled:false,capabilities:[]});
    if(body.action==='list')return send({items:[]});
    return send({id:'synthetic-conversation',version:0,messages:[],jobs:[]});
   }
    if(p==='/telegram-capture/settings')return send({available:true,bots:[],bindings:[],projects,can_manage:true});
    if(p==='/telegram-capture/items')return send({items:[],total:0,pending:0});
    if(p==='/inbox-board/meta')return send({enabled:true,configuration:config,preferences:{revision:1,value:{}},can_manage:true,projects});
   if(p==='/inbox-board/query')return send({configuration:config,summary:{tickets:0,clients:0,messages:0,technical_events:0,unverified_clients:0,columns:5},columns:config.value.columns.map(c=>({...c,total:0,clients:0,messages:0,offset:0,more:false,items:[]}))});
   if(p==='/inbox-board/preferences')return send({revision:body.revision+1,value:body});
   if(p.endsWith('/media-stats'))return send({total:45,text_total:42});
   if(p.endsWith('/dashboard'))return send({name:projects[0].name,courses:[],branches:[],base_chain:null});
   if(p.endsWith('/overview'))return send({counts:{},money:{}});
   if(p.endsWith('/contacts'))return send({items:[person],total:1});
   if(['/deals','/products','/tasks','/orders','/campaigns','/promos'].some(x=>p.endsWith(x))||p==='/staff')return send([]);
   if(p.endsWith('/inbox')||p.endsWith('/branches')||p.endsWith('/media-assets')||p.endsWith('/hub')||p==='/portals')return send({items:[],links:[]});
   return send({enabled:false,items:[],connections:[],labels:{}});
  }
  res.setHeader('content-type','text/html; charset=utf-8');res.end('<!doctype html><html lang="ru"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/app.css"><div id="root"></div><script src="/app.js"></script></html>');
 });
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const url='http://127.0.0.1:'+server.address().port;
 if(process.argv.includes('--serve')){fs.writeFileSync(path.join(output,'fixture-server.json'),JSON.stringify({url,pid:process.pid}));console.log(JSON.stringify({url,pid:process.pid,isolated:true}));return;}
 const {chromium}=require(process.env.R2_PLAYWRIGHT_MODULE||'@playwright/test');browser=await chromium.launch({headless:true,...process.env.R2_CHROME_PATH?{executablePath:process.env.R2_CHROME_PATH}:{}});
 for(const status of [401,503]){
  const page=await browser.newPage();let failing=true;const redirects=[];
  page.on('request',r=>{if(r.url().includes('/oidc/login'))redirects.push(r.url())});
  await page.route('**/api/crm/inbox-board/meta',r=>failing?r.fulfill({status,contentType:'application/json',body:JSON.stringify({detail:status===401?'Откройте панель из Telegram':'Сервис временно недоступен'})}):r.continue());
  await page.goto(url+'/#activity');
  if(status===401){
   const login=page.getByRole('link',{name:'Войти в рабочее место',exact:true});await login.waitFor();
   assert.equal(await login.getAttribute('href'),'/api/crm/oidc/login?return_to=%2Fcrm%2F');
   assert.equal(await page.getByText('Откройте панель из Telegram',{exact:true}).count(),0);
  }else{await page.getByRole('button',{name:'Повторить загрузку',exact:true}).waitFor();}
  assert.equal(redirects.length,0,'Secondary auth error must not trigger an automatic redirect');
  failing=false;
  if(status===503){await page.getByRole('button',{name:'Повторить загрузку',exact:true}).click();await page.locator('.activity-board').waitFor();}
  await page.getByRole('link',{name:'Подключить Telegram',exact:true}).first().click();
  await page.getByRole('heading',{name:'Приём пересылок из Telegram',exact:true}).waitFor();
  await page.close();
 }
 {
  const page=await browser.newPage();
  await page.route('**/api/crm/telegram-capture/settings',r=>r.fulfill({status:401,contentType:'application/json',body:JSON.stringify({detail:'Откройте панель из Telegram'})}));
  await page.goto(url+'/#connections');await page.getByRole('link',{name:'Войти в рабочее место',exact:true}).waitFor();
  assert.equal(await page.getByText('Откройте панель из Telegram',{exact:true}).count(),0);await page.close();
 }
 for(const status of [403,500,503]){
  const page=await browser.newPage();let failing=true;const redirects=[];
  page.on('request',request=>{if(request.url().includes('/oidc/login'))redirects.push(request.url())});
  await page.route('**/api/crm/me',route=>failing?route.fulfill({status,contentType:'application/json',body:JSON.stringify({detail:status===403?'Доступ отключён':'Проверка прав временно недоступна'})}):route.continue());
  await page.goto(url);await page.getByRole('heading',{name:status===403?'Нет доступа к рабочему месту':'Рабочее место временно недоступно'}).waitFor();
  assert.equal(redirects.length,0,'A failed /me must not restart SSO');
  failing=false;await page.getByRole('button',{name:'Повторить проверку'}).click();await page.locator('.workspace').waitFor();
  assert.equal(redirects.length,0,'Retry must use the existing session');await page.close();
 }
  for(const width of [360,390,430,1440]){
  const page=await browser.newPage({viewport:{width,height:960}});page.on('pageerror',e=>failures.push(e.message));
  await page.goto(url);await page.locator('.workspace').waitFor();
  if(width<800)await page.getByRole('button',{name:'Открыть меню',exact:true}).click();
  assert.equal(await page.getByRole('navigation',{name:'Основные разделы'}).getByRole('button').count(),7);
  await page.getByRole('navigation',{name:'Основные разделы'}).getByRole('button',{name:'Люди',exact:true}).click();
  await page.getByText('Мария Иванова',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await page.screenshot({path:path.join(output,'people-'+width+'.png'),fullPage:true});
  if(width<800)await page.getByRole('button',{name:'Открыть меню',exact:true}).click();
  await page.getByRole('navigation',{name:'Основные разделы'}).getByRole('button',{name:'Настройки',exact:true}).click();
  for(const [label,theme] of [['Белое','white'],['Бежевое','cream'],['Ночное','night']]){
   await page.getByLabel('Оформление',{exact:true}).selectOption(theme);await page.waitForFunction(t=>document.querySelector('.workspace').dataset.theme===t,theme);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  }
  await page.screenshot({path:path.join(output,'settings-night-'+width+'.png'),fullPage:true});await page.close();
 }
 const desktop=await browser.newPage({viewport:{width:1440,height:1000}});desktop.on('pageerror',e=>failures.push(e.message));
 await desktop.goto(url+'/?project=p#workspace-settings');await desktop.locator('.workspace-settings').waitFor();
 await desktop.waitForFunction(()=>document.querySelector('.workspace-summary')?.innerText.includes('42'));
 assert.equal(new URL(desktop.url()).searchParams.get('project'),'p');
 await desktop.getByLabel('ИИ-помощник',{exact:true}).selectOption('pinned');
 await desktop.waitForFunction(()=>document.querySelector('solo-copilot')?.shadowRoot?.getElementById('panel')?.hidden===false);
 await desktop.locator('solo-copilot textarea').fill('Черновик первого проекта');
 await desktop.locator('.sidebar select[aria-label="Проект"]').selectOption('other');
 await desktop.waitForFunction(()=>document.querySelector('solo-copilot')?.shadowRoot?.getElementById('send')?.disabled===true);
 assert.equal(await desktop.locator('solo-copilot textarea').inputValue(),'');
 await desktop.locator('.sidebar select[aria-label="Проект"]').selectOption('p');
 await desktop.waitForFunction(()=>document.querySelector('solo-copilot')?.shadowRoot?.getElementById('text')?.value==='Черновик первого проекта');
 await desktop.locator('solo-copilot button[aria-label="Закрыть"]').click();
 await desktop.waitForFunction(()=>document.querySelector('.workspace')?.dataset.assistant==='overlay');
 assert.ok(await desktop.locator('.main-area').evaluate(e=>parseFloat(getComputedStyle(e).paddingRight)<100));
 const queried=desktop.waitForRequest(r=>r.url().endsWith('/inbox-board/query')&&r.method()==='POST'&&r.postDataJSON().state==='reply');
 await desktop.getByRole('button',{name:'2 Нужен ответ',exact:true}).click();
 const selectedQuery=(await queried).postDataJSON();assert.equal(selectedQuery.project_id,'p');assert.equal(selectedQuery.period,'all');
 await desktop.getByRole('button',{name:'Все состояния',exact:true}).waitFor();
 await desktop.reload();await desktop.locator('.activity-board').waitFor();assert.equal(new URL(desktop.url()).searchParams.get('project'),'p');
 await desktop.getByRole('navigation',{name:'Основные разделы'}).getByRole('button',{name:'Люди',exact:true}).click();
 await desktop.getByRole('button',{name:'+ Добавить человека',exact:true}).click();
 const form=desktop.getByRole('dialog',{name:'Новый клиент'});await form.waitFor();await form.locator('input').first().fill('Несохранённое имя');
 desktop.once('dialog',d=>d.dismiss());await form.getByRole('button',{name:'Закрыть форму',exact:true}).click();assert.ok(await form.isVisible());
 desktop.once('dialog',d=>d.accept());await form.getByRole('button',{name:'Закрыть форму',exact:true}).click();await form.waitFor({state:'hidden'});
 await desktop.screenshot({path:path.join(output,'people-1440-final.png'),fullPage:true});await desktop.close();
  await require('./chain-tools.browser.cjs')();
  assert.deepEqual(failures,[]);fs.writeFileSync(path.join(output,'browser-result.json'),JSON.stringify({passed:true,widths:[360,390,430,1440],failures}));console.log('Workspace browser checks passed');
 }finally{if(!process.argv.includes('--serve')){await browser?.close();if(server)await new Promise(r=>server.close(r));const resolved=fs.realpathSync(tmp);assert.ok(resolved.startsWith(root+path.sep)&&path.basename(resolved).startsWith('.workspace-browser-'));fs.rmSync(resolved,{recursive:true,force:true});}}
})().catch(e=>{console.error(e);console.error(JSON.stringify({uiFailures:failures,lastCalls:calls.slice(-12)}));process.exitCode=1;});
