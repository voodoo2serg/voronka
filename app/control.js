/** Shared native management page. Every operation is reauthorized by the host and Hub. */
const script = document.querySelector('script[data-hub-control]');
const base = script?.dataset.base;
const home = script?.dataset.home;
const root = document.createElement('main');
document.body.append(root);
const shadow = root.attachShadow({mode:'open'});
let production=false;
const isCloud=name=>['google/gemma-4-31b-it:free','nvidia/nemotron-3.5-lightning:free'].includes(name);
let meta, caps=[], activeModel='llama3.2:1b', scope, tab='memory', epoch=0, timer, builderId=null;
const labels={GENERATING:'Подготовка',DRAFT:'Черновик',SIMULATED:'Проверено',APPROVED:'Согласовано',SAVED:'Сохранено',COMPENSATED:'Отменено',candidate:'Предложено',review:'На проверке',approved:'Утверждено',rejected:'Отклонено',revoked:'Не используется',READY:'Готов',QUARANTINED:'Не прошёл проверку',STAGED:'Ожидает проверки',PENDING:'Публикуется',ACTIVE:'Опубликован',REVOKED:'Не используется',CREATED:'Создано',PLANNING:'Подготовка',VALIDATING:'Проверка',SIMULATING:'Предпросмотр',APPROVAL:'Ждёт подтверждения',RUNNING:'Выполняется',VERIFYING:'Проверка результата',COMPLETED:'Готово',FAILED:'Ошибка',BLOCKED:'Приостановлено',PARTIAL:'Выполнено частично',CANCELLED:'Остановлено'};
const errors={external_confirmation_required:'Облачная модель доступна только в диалоге с подтверждением передачи учебной переписки. Для заданий выберите локальную модель.',external_cost_check_required:'Облачная модель остановлена: администратору нужно проверить расходы.',pilot_report_not_found:'Отчёт не найден или недоступен.',pilot_report_integrity:'Не удалось подтвердить целостность отчёта. Обратитесь к администратору.',pilot_check_too_frequent:'Проверка уже выполняется или только что завершилась. Повторите через минуту.',builder_connections_required:'Администратору нужно подключить тестовые проекты CRM и Signal.',simulate_current_plan:'Сначала проверьте текущий план.',approval_stale:'Настройки изменились. Нужно повторное согласование.',plan_or_policy_changed:'План или настройки изменились. Подготовьте новый черновик.',native_builder_denied:'Не удалось подтвердить права или версию черновика в CRM/Signal.',approval_required:'Сначала согласуйте текущий план.',only_inactive_email_draft_supported:'Сейчас доступны только учебные email-цепочки без отправки.',builder_busy:'Дождитесь подготовки предыдущего черновика.',capability_required:'Недостаточно прав.',version_conflict:'Данные изменились. Обновите список.',agent_test_required:'Сначала завершите проверку этой версии помощника.',knowledge_not_configured:'Подключите сервис знаний в настройках.',storage_probe_failed:'Не удалось проверить доступ к хранилищу.',knowledge_probe_failed:'Не удалось проверить сервис знаний.',storage_not_configured:'Подключите хранилище в настройках.',encryption_not_configured:'Администратору сервера нужно подключить защиту данных.',scanner_not_configured:'Проверка файлов ещё не подключена.',scanner_unavailable:'Проверка файлов временно недоступна.',context_limit:'Для текущей модели нужно сократить вопрос или обязательные заметки.',knowledge_not_ready:'Материалы ещё не готовы к использованию.',invalid_request:'Проверьте заполненные поля.',parent_not_running:'Задание уже остановлено.'};
function el(tag,text,cls){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node;}
function field(label,type='text',value=''){const wrap=el('label',label);const input=type==='textarea'?el('textarea'):el('input');if(type!=='textarea')input.type=type;input.value=value;if(actionBusy){input.disabled=true;input.dataset.busyDisabled='1';}wrap.append(input);return [wrap,input];}
let actionBusy=false;
function button(text,run,cls=''){
 const node=el('button',text,cls),interrupt=text==='Остановить';node.type='button';
 if(interrupt)node.dataset.interrupt='1';
 if(actionBusy&&!interrupt){node.disabled=true;node.dataset.busyDisabled='1';}
 node.onclick=async()=>{
  if(node.disabled||(actionBusy&&!interrupt))return;
  if(!interrupt){
   actionBusy=true;notify('');
   for(const b of shadow.querySelectorAll('button:not([data-interrupt]),input,select,textarea'))if(!b.disabled){b.disabled=true;b.dataset.busyDisabled='1';}
  }else node.disabled=true;
  try{await run();}catch(e){notify(e.message,true);}finally{
   if(!interrupt){actionBusy=false;for(const b of shadow.querySelectorAll('[data-busy-disabled]')){b.disabled=false;delete b.dataset.busyDisabled;}}
   else node.disabled=false;
  }
 };
 return node;
}
function select(label,options,value){const wrap=el('label',label),node=el('select');node.setAttribute('aria-label',label);for(const [v,t] of options){const o=el('option',t);o.value=v;node.append(o);}if(value!==undefined)node.value=value;if(actionBusy){node.disabled=true;node.dataset.busyDisabled='1';}wrap.append(node);return [wrap,node];}
function check(label,value=false){const wrap=el('label','', 'check'),node=el('input');node.type='checkbox';node.checked=value;if(actionBusy){node.disabled=true;node.dataset.busyDisabled='1';}wrap.append(node,document.createTextNode(label));return [wrap,node];}
function notify(text,bad=false){const node=shadow.getElementById('notice');if(node){node.textContent=text;node.className=bad?'bad':'';}}
async function raw(action,payload={}){
 const stamp=epoch;
 const response=await fetch(base+'/request',{method:'POST',credentials:'same-origin',headers:{'content-type':'application/json','x-hub-csrf':meta.csrf},body:JSON.stringify({action,scope_id:scope,...payload})});
 if(stamp!==epoch)throw Error('Проект изменился.');
 let data;try{data=await response.json();}catch{throw Error('Сервис временно недоступен.');}
 if(!response.ok){if([401,403].includes(response.status)){shadow.getElementById('content')?.replaceChildren();throw Error('Доступ изменился. Обновите страницу.');}throw Error(errors[data.detail||data.code]||'Не удалось выполнить действие. Попробуйте ещё раз.');}
 if(stamp!==epoch)throw Error('Проект изменился.');
 return data;
}
const call=(op,data={},id=null,revision=null)=>raw('workspace',{payload:{op,data,id,expected_revision:revision}});
function card(title,text){const node=el('article');node.append(el('h3',title));if(text)node.append(el('p',text));return node;}
function statusLabel(value){return labels[value]||value;}
async function boot(){
 try{
  const response=await fetch(base+'/meta',{credentials:'same-origin',cache:'no-store'});
  if(!response.ok)throw Error('Войдите в сервис, чтобы открыть помощника.');
  meta=await response.json();if(!meta.enabled)throw Error('Помощник пока выключен.');
  scope=meta.scopes[0]?.id;
  {const status=await call('status');production=status.data_class==='production';caps=status.capabilities;activeModel=status.model||'llama3.2:1b';}
  shell();await render();
 }catch(e){shadow.replaceChildren(el('p',e.message));const link=el('a','Вернуться в сервис');link.href=home||'/';shadow.append(link);}
}
function shell(){
 shadow.innerHTML='<style>:host{font:16px/1.5 system-ui;color:#293d49}*{box-sizing:border-box}[hidden]{display:none!important}main{max-width:1120px;margin:auto;padding:24px 18px 64px}header{display:flex;align-items:center;gap:14px;flex-wrap:wrap}h1{font-size:clamp(26px,4vw,36px);margin:0}h2{font-size:23px;margin:12px 0}h3{font-size:18px;margin:0 0 8px}a{color:#8e4235}nav{display:flex;gap:8px;overflow:auto;padding:20px 0}button,input,textarea,select{font:inherit;min-height:44px;border:1px solid #b9b8ad;border-radius:10px;padding:10px;background:#fff;color:#293d49;max-width:100%}button{cursor:pointer}button:disabled{opacity:.55;cursor:default}button.active,.accent{background:#a65343;color:#fff;border-color:#a65343}nav button{white-space:nowrap}article,form,.panel{background:#fff;border:1px solid #dfd6c6;border-radius:14px;padding:18px;margin:14px 0}label{display:grid;gap:6px;margin:12px 0}input,textarea,select{width:100%}textarea{min-height:100px;resize:vertical}.check{display:flex;align-items:center;gap:9px}.check input{width:20px;min-height:20px}.actions{display:flex;gap:8px;flex-wrap:wrap}.muted{color:#4b5d6c;font-size:14px}.badge{display:inline-block;background:#edf1e9;color:#33442f;border-radius:18px;padding:4px 10px;font-size:13px}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:65vh;overflow:auto;font-size:13px}.bad{color:#a12924}#notice{min-height:26px}button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,a:focus-visible{outline:3px solid #daa520;outline-offset:2px}@media(max-width:600px){main{padding:18px 12px}.actions button{flex:1}article,form,.panel{padding:14px}}</style><main><header><h1>Помощник · Соло-PR</h1><a id="home">Вернуться в сервис</a></header><div id="project"></div><nav aria-label="Разделы помощника"></nav><p id="notice" role="status"></p><section id="content"></section></main>';
 document.body.style.margin='0';document.body.style.background='#fdf5e6';
 shadow.getElementById('home').href=home||'/';
 const [wrap,project]=select('Проект',meta.scopes.map(x=>[x.id,x.name]),scope);shadow.getElementById('project').append(wrap);
 project.onchange=async()=>{scope=project.value;builderId=null;epoch++;clearTimeout(timer);shadow.getElementById('content').replaceChildren();shadow.querySelector('nav').replaceChildren();try{{const status=await call('status');production=status.data_class==='production';caps=status.capabilities;activeModel=status.model||'llama3.2:1b';}tab='memory';shell();await render();}catch(e){notify(e.message,true);}};
 const tabs=[['memory','Заметки'],['history','Переписка'],['jobs','Задания']];
 if(caps.includes('builder.write'))tabs.unshift(['builder','Конструктор']);
 if(caps.includes('knowledge.manage'))tabs.push(['knowledge','Материалы']);
 if(caps.includes('hub.manage'))tabs.push(['agents','Помощники'],['settings','Настройки']);
 if(caps.includes('inspect')&&caps.includes('hub.manage'))tabs.push(['pilot','Проверка системы']);
 if(caps.includes('inspect'))tabs.push(['inspect','Разбор ответа']);
 for(const [key,name] of tabs){const b=button(name,async()=>{tab=key;await render();});b.dataset.tab=key;shadow.querySelector('nav').append(b);}
}
async function render(){
 clearTimeout(timer);notify('');const content=shadow.getElementById('content');content.replaceChildren();
 for(const b of shadow.querySelectorAll('nav button'))b.classList.toggle('active',b.dataset.tab===tab);
 const target=el('div');content.append(target);
 if(isCloud(activeModel)&&['builder','jobs','agents'].includes(tab)){target.append(card('Выберите локальную модель','Для этого раздела нужна Llama. Облачная модель доступна в диалоге с подтверждением передачи переписки.'),button('Открыть настройки',async()=>{tab='settings';await render();}));return;}
 try{await ({pilot,builder,memory,history,jobs,knowledge,agents,settings,inspect}[tab]||memory)(target);}catch(e){notify(e.message,true);}
}
async function memory(target){
 target.append(el('h2','Заметки для следующих ответов'));
 const form=el('form');const [label,text]=field('Что запомнить','textarea');text.maxLength=500;
 const [vLabel,visibility]=select('Кому доступно',[['personal','Только мне'],['workspace','Участникам проекта']]);
 const [kLabel,kind]=select('Тип заметки',[['preference','Предпочтение'],['fact','Факт'],['decision','Решение'],['lesson','Опыт'],['rule','Предложение правила']]);
 const [cLabel,confirm]=check('Это учебный пример без персональных данных');cLabel.hidden=production;
 form.append(label,vLabel,kLabel,cLabel,button('Предложить заметку',async()=>{if((!production&&!confirm.checked)||!text.value.trim())throw Error('Заполните заметку и подтвердите учебный пример.');await call('memory.propose',{text:text.value,kind:kind.value,visibility:visibility.value,source:{kind:'manual'},synthetic_confirmed:!production&&confirm.checked});await render();},'accent'));form.onsubmit=e=>e.preventDefault();target.append(form);
 const data=await call('memory.list');
 if(!data.items.length)target.append(el('p','Заметок пока нет.'));
 for(const m of data.items){
  const node=card(m.text);node.append(el('span',statusLabel(m.state),'badge'),el('p',m.visibility==='personal'?'Личная заметка':'Заметка проекта','muted'));
  node.append(el('p',m.source.kind==='manual'?'Источник: введено вручную':m.source.kind==='message'?'Источник: переписка':'Источник: материал','muted'));
  const actions=el('div',undefined,'actions');
  const permitted=m.visibility==='personal'||caps.includes('memory.review');
  if(permitted){
   if(m.state==='candidate')actions.append(button('Проверить',async()=>{await call('memory.review',{},m.id,m.revision);await render();}));
   if(m.state==='review')actions.append(button('Утвердить',async()=>{await call('memory.approve',{},m.id,m.revision);await render();},'accent'));
   if(['candidate','review'].includes(m.state))actions.append(button('Отклонить',async()=>{await call('memory.reject',{},m.id,m.revision);await render();}));
   if(m.state==='approved'){
    actions.append(button('Заменить',async()=>{const [w,t]=field('Новая формулировка','textarea',m.text);node.append(w,button('Передать на проверку',async()=>{await call('memory.supersede',{text:t.value},m.id,m.revision);await render();}));}));
    actions.append(button('Не использовать',async()=>{await call('memory.revoke',{},m.id,m.revision);await render();}));
   }
  }
  node.append(actions);target.append(node);
 }
}
async function settings(target){
 target.append(el('h2','Настройки'));
 const current=await call('settings.get'),available=await call('agents.list'),catalog=await call('models.list');const spec=current.spec;
 const [modelLabel,model]=select('Модель',catalog.items.map(x=>[x.name,x.name==='llama3.2:1b'?'Llama 1B — легче':x.name==='llama3.2:3b'?'Llama 3B':x.name==='google/gemma-4-31b-it:free'?'Gemma 4 31B · OpenRouter · бесплатно':x.name==='nvidia/nemotron-3.5-lightning:free'?'Nemotron Lightning · OpenRouter · бесплатно':x.name]),spec.fixed_model);
 const [mLabel,mode]=select('Режим',spec.external_enabled?[['free-only','Бесплатная облачная модель']]:[['local-only','Локальная модель']],spec.external_enabled?'free-only':'local-only');
 const [aLabel,agent]=select('Помощник по умолчанию',[['','Стандартный'],...available.published.filter(x=>x.agent_key!=='default'&&x.spec.model===activeModel).map(x=>[x.id,x.spec.name+' · версия '+x.revision])],available.published.some(x=>x.id===spec.default_agent_id&&x.agent_key!=='default'&&x.spec.model===activeModel)?spec.default_agent_id:'');
 model.onchange=()=>{agent.replaceChildren();for(const [id,name] of [['','Стандартный'],...available.published.filter(x=>x.agent_key!=='default'&&x.spec.model===model.value).map(x=>[x.id,x.spec.name+' · версия '+x.revision])]){const option=el('option',name);option.value=id;agent.append(option);}agent.value='';};
 const [memLabel,mem]=check('Использовать утверждённые заметки',spec.memory),[knLabel,kn]=check('Использовать опубликованные материалы',spec.knowledge),[enLabel,en]=check('Помощник включён в этом проекте',spec.enabled);
 const thresholds=spec.thresholds.map((v,i)=>{const [w,n]=field('Порог '+(i+1)+' (%)','number',v);n.min='1';n.max='100';n.step='1';return [w,n];});
 const limits=el('details');limits.append(el('summary','Предупреждения о заполнении контекста'));for(const [w] of thresholds)limits.append(w);
 const panel=el('div',undefined,'panel');panel.append(limits,modelLabel,mLabel,aLabel,memLabel,knLabel,enLabel,el('p',spec.external_enabled?(production?'Сообщения отправляются в OpenRouter.':'Учебная переписка отправляется OpenRouter.'):'Локальная модель на сервере.','muted'),button('Сохранить',async()=>{await call('settings.save',{...spec,thresholds:thresholds.map(([,n])=>Number(n.value)),mode:isCloud(model.value)?'free-only':'local-only',local_only:!isCloud(model.value),external_enabled:isCloud(model.value),fixed_model:model.value,default_agent_id:agent.value||null,memory:mem.checked,knowledge:kn.checked,enabled:en.checked},null,current.revision);activeModel=model.value;await render();notify('Настройки сохранены.');},'accent'));target.append(panel);
 target.append(el('h2','Подключения'));
 const connections=await call('connections.status');
 for(const c of connections.items){const row=el('div',undefined,'panel');row.append(el('p',(c.kind==='storage'?'Хранилище':'Знания')+': '+(c.configured?'настроено':'не настроено')));row.append(button('Проверить '+(c.kind==='storage'?'хранилище':'знания'),async()=>{await call('connections.test',{kind:c.kind});notify('Подключение работает.');}));target.append(row);}
 const [tLabel,type]=select('Сервис',[['storage','Хранилище MinIO'],['raga','Знания RAGA']]);
 const [keyLabel,key]=field('Access key'),[secretLabel,secret]=field('Secret key / токен','password');
 secret.autocomplete='new-password';const connection=el('div',undefined,'panel');connection.append(tLabel,keyLabel,secretLabel);
 type.onchange=()=>{keyLabel.hidden=type.value!=='storage';key.value='';secret.value='';};
 connection.append(button('Сохранить подключение',async()=>{const data=type.value==='storage'?{kind:'storage',access_key:key.value,secret_key:secret.value}:{kind:'raga',token:secret.value};await call('connections.save',data);key.value='';secret.value='';await render();},'accent'));
 target.append(connection);
}
async function knowledge(target){
 target.append(el('h2','Материалы'),button('Обновить',render));
 const [fLabel,file]=field('Загрузить материал','file');file.accept='.md,.txt,.json,.pdf,.docx';
 const [cLabel,confirm]=check('Это учебный материал без персональных данных');cLabel.hidden=production;
 const upload=el('div',undefined,'panel');upload.append(fLabel,cLabel,button('Загрузить',async()=>{
  if(!file.files[0]||(!production&&!confirm.checked))throw Error('Выберите файл и подтвердите учебный материал.');
  const stamp=epoch;const form=new FormData();form.append('file',file.files[0]);form.append('synthetic_confirmed',String(!production&&confirm.checked));
  const response=await fetch(base+'/files?scope_id='+encodeURIComponent(scope),{method:'POST',credentials:'same-origin',headers:{'x-hub-csrf':meta.csrf},body:form});
  if(stamp!==epoch)throw Error('Проект изменился.');
  if(!response.ok){let d={};try{d=await response.json();}catch{}throw Error(errors[d.detail||d.code]||'Не удалось загрузить файл.');}
  await render();
 },'accent'));target.append(upload);
 const data=await call('files.list');
 for(const f of data.items){
  const node=card(f.name);node.append(el('span',statusLabel(f.state),'badge'));if(f.state==='QUARANTINED')node.append(el('p',f.reason==='synthetic_text_only'?'В материале есть контакты или данные, похожие на секрет. Подготовьте учебную копию.':'Файл не прошёл проверку безопасности.','muted'));const actions=el('div',undefined,'actions');
  if(f.state==='READY'){
   actions.append(button('Использовать в ответах',async()=>{await call('knowledge.publish',{file_id:f.id,title:f.name});await render();},'accent'));
   const a=el('a','Скачать');a.href=base+'/files/'+encodeURIComponent(f.id)+'?scope_id='+encodeURIComponent(scope);actions.append(a);
  }
  if(f.state==='STAGED')actions.append(button('Повторить проверку',async()=>{await call('files.reconcile',{},f.id);await render();}));
  if(f.state!=='REVOKED')actions.append(button('Не использовать',async()=>{await call('files.revoke',{},f.id);await render();}));
  node.append(actions);target.append(node);
 }
 const docs=await call('knowledge.list');target.append(el('h2','В ответах помощника'));
 for(const d of docs.items){
  const node=card(d.title);node.append(el('span',statusLabel(d.state),'badge'),el('p','Версия '+d.revision,'muted'));
  if(d.state!=='REVOKED')node.append(button('Не использовать',async()=>{await call('knowledge.revoke',{},d.id,d.revision);await render();}));
  target.append(node);
 }
 if(docs.items.some(x=>x.state==='PENDING'))timer=setTimeout(()=>{if(tab==='knowledge')render();},5000);
}
async function agents(target){
 target.append(el('h2','Помощники'));
 const data=await call('agents.list');const form=el('div',undefined,'panel');
 const [nLabel,name]=field('Название'),[iLabel,instructions]=field('Как должен отвечать помощник','textarea');
 instructions.maxLength=300;
 const [kLabel,kind]=select('Назначение',[['ASSISTANT','Помощник'],['WRITER','Автор текстов'],['HELP','Справка'],['DIAGNOSTIC','Диагностика'],['BUILDER','Конструктор'],['DIALOG','Диалог']]);
 const [memLabel,mem]=check('Использовать утверждённые заметки',true),[knLabel,kn]=check('Использовать опубликованные материалы');
 let editing=null;
 form.append(nLabel,iLabel,kLabel,memLabel,knLabel,button('Сохранить черновик',async()=>{const spec={name:name.value,kind:kind.value,instructions:instructions.value,model:activeModel,autonomy:1,tools:[],memory:mem.checked,knowledge:kn.checked};await call('agents.save',spec,editing?.id||null,editing?.revision||null);await render();},'accent'));target.append(form);
 for(const d of data.drafts){
  const node=card(d.spec.name,'Черновик');node.append(button('Изменить',async()=>{editing=d;name.value=d.spec.name;instructions.value=d.spec.instructions;kind.value=d.spec.kind;mem.checked=d.spec.memory;kn.checked=d.spec.knowledge;name.focus();}));
  const [testLabel,testQuestion]=field('Вопрос для проверки','textarea','Напиши краткое приветствие');testQuestion.maxLength=200;node.append(testLabel);
  node.append(button('Проверить',async()=>{const test=await call('agents.test',{text:testQuestion.value},d.id);notify('Проверяю помощника…');const poll=async()=>{const h=await raw('history',{conversation_id:test.conversation_id});const j=h.jobs.find(x=>x.id===test.job_id);if(j&&['COMPLETED','FAILED','CANCELLED'].includes(j.state)){notify(j.state==='COMPLETED'?'Проверка пройдена. Можно опубликовать.':'Проверка не прошла.',j.state!=='COMPLETED');return;}timer=setTimeout(poll,1500);};await poll();}));
  node.append(button('Опубликовать',async()=>{await call('agents.publish',{},d.id,d.revision);await render();},'accent'));target.append(node);
 }
 for(const a of data.published){
  const node=card(a.spec.name,'Опубликован · версия '+a.revision);
  node.append(button('Создать копию',async()=>{editing=null;name.value=a.spec.name+' — копия';instructions.value=a.spec.instructions;kind.value=a.spec.kind;mem.checked=a.spec.memory;kn.checked=a.spec.knowledge;name.focus();}));target.append(node);
 }
}
async function history(target){
 target.append(el('h2','Переписка'));
 const conversations=await raw('list');
 const [w,cid]=select('Диалог',conversations.items.map(x=>[x.id,new Date(x.created*1000).toLocaleString('ru-RU')]));target.append(w);
 const [qLabel,q]=field('Найти в моей переписке');const results=el('div');target.append(qLabel,button('Найти',async()=>{const data=await call('history.search',{query:q.value});results.replaceChildren();for(const item of data.items)results.append(card(item.role==='user'?'Вы':'Помощник',item.content));}),results);
 if(caps.includes('history.export'))target.append(button('Скачать переписку',async()=>{
  if(!cid.value)throw Error('Пока нет диалогов.');let after=0,items=[];for(let i=0;i<1000;i++){const page=await call('history.export',{conversation_id:cid.value,after});items.push(...page.items);if(!page.has_more)break;if(i===999)throw Error("Переписка слишком велика для одной выгрузки.");after=page.after;}
  const url=URL.createObjectURL(new Blob([JSON.stringify({messages:items},null,2)],{type:'application/json'}));const a=el('a');a.href=url;a.download='Переписка Соло-PR.json';a.click();URL.revokeObjectURL(url);
 }));
}
async function jobs(target){
 target.append(el('h2','Задания'));
 const [w,text]=field('Учебное задание','textarea');text.maxLength=200;const [rLabel,review]=check('Подтвердить перед выполнением');
 target.append(w,rLabel,button('Подготовить задание',async()=>{const cid=(await raw('create')).id;const steps=[];if(review.checked)steps.push({key:'review',operation:'human.review',input:{text:'Подтверждение'},depends_on:[]});steps.push({key:'answer',operation:'agent.invoke',input:{text:text.value},depends_on:review.checked?['review']:[]});await call('jobs.create',{conversation_id:cid,operation_key:crypto.randomUUID(),steps});await render();},'accent'));
 const data=await call('jobs.list');
 for(const j of data.items){
  const node=card(j.title||'Задание',new Date(j.created*1000).toLocaleString('ru-RU'));for(const r of j.outputs||[])if(r.output.text)node.append(el('p',r.output.text));node.append(el('span',statusLabel(j.state),'badge'));
  if(['CREATED','PLANNING','VALIDATING','SIMULATING','BLOCKED','APPROVAL'].includes(j.state))node.append(button(j.state==='APPROVAL'?'Подтвердить':'Продолжить',async()=>{await call('jobs.advance',{expected_state:j.state},j.id);await render();}));
  if(!['COMPLETED','FAILED','CANCELLED'].includes(j.state))node.append(button('Остановить',async()=>{await call('jobs.cancel',{},j.id);await render();}));target.append(node);
 }
 if(data.items.some(x=>x.state==='RUNNING'))timer=setTimeout(()=>{if(tab==='jobs')render();},2000);
}
async function inspect(target){
 target.append(el('h2','Разбор ответа'));
 const conversations=await raw('list');const [w,cid]=select('Диалог',conversations.items.map(x=>[x.id,new Date(x.created*1000).toLocaleString('ru-RU')]));
 const [jLabel,jid]=select('Ответ',[]),[cLabel,details]=check('Показать отправленный контекст');
 const output=el('pre');target.append(w,jLabel,cLabel);
 const refresh=async()=>{jid.replaceChildren();if(!cid.value)return;const h=await raw('history',{conversation_id:cid.value});for(const j of h.jobs){const o=el('option',new Date(j.created*1000).toLocaleString('ru-RU')+' · '+statusLabel(j.state));o.value=j.id;jid.append(o);}};
 cid.onchange=refresh;await refresh();
 target.append(button('Открыть разбор',async()=>{if(!jid.value)throw Error('Сначала получите ответ помощника.');const data=await call('trace.get',{include_payload:details.checked},jid.value);output.textContent=JSON.stringify(data,null,2);}),output);
}

async function builder(target){
 target.append(el('h2','Конструктор email-цепочки'));
 const list=await call('builder.list');
 if(!builderId){
  const requestKey=crypto.randomUUID();
  const [w,request]=field('Что нужно подготовить','textarea');request.maxLength=200;
  const [cw,count]=select('Количество писем',[['','Определить по запросу'],['1','1'],['2','2'],['3','3']]);
  const [dw,delay]=field('Интервал между письмами (минут)','number');delay.min='0';delay.max='43200';delay.step='1';
  const [confirmw,confirmed]=check('Это учебный пример без персональных данных');
  target.append(w,cw,dw,confirmw,button('Подготовить черновик',async()=>{
   if(!confirmed.checked)throw Error('Подтвердите учебный пример.');
   const data={request:request.value,synthetic_confirmed:true,request_key:requestKey};
   if(count.value)data.count=Number(count.value);if(delay.value!=='')data.delay_seconds=Number(delay.value)*60;
   const result=await call('builder.create',data);
   if(result.needs_input){if(result.count)count.value=String(result.count);if(result.delay_seconds!==null)delay.value=String(result.delay_seconds/60);notify(result.questions.join(' '));return;}
   builderId=result.id;await render();
  },'accent'));
  for(const item of list.items){const c=card(item.title);c.append(button('Открыть',async()=>{builderId=item.id;await render();}));target.append(c);}
  return;
 }
 const current=await call('builder.get',{},builderId);
 const states={GENERATING:'Готовлю черновики',DRAFT:'Черновик готов',SIMULATED:'Проверено без отправки',APPROVED:'Согласовано',SAVED:'Сохранено в CRM и Signal',PARTIAL:'Сохранено частично',BLOCKED:'Подготовка остановлена',CANCELLED:'Остановлено',COMPENSATED:'Подготовка отменена'};
 target.append(button('К списку',async()=>{builderId=null;await render();}),el('p',states[current.state]||'Подготовка'),el('p','Учебная цепочка. Письма не отправляются.','muted'));
 const editable=['DRAFT','SIMULATED','APPROVED'].includes(current.state);
 const draft=structuredClone(current.spec);const inputs=[];
 for(let i=0;i<draft.steps.length;i++){
  const step=draft.steps[i],c=card('Письмо '+(i+1));
  const [sw,subject]=field('Тема письма '+(i+1),'text',step.subject),[bw,body]=field('Текст письма '+(i+1),'textarea',step.body);
  const [dw,delay]=field('Пауза перед письмом '+(i+1)+' (минут)','number',step.delay_seconds/60);delay.min='0';delay.max='43200';delay.step='1';
  subject.maxLength=150;body.maxLength=1000;subject.disabled=!editable;body.disabled=!editable;delay.disabled=!editable||i===0;
  inputs.push({subject,body,delay});c.append(sw,bw,dw);target.append(c);
 }
 const actions=el('div',undefined,'actions');
 if(editable)actions.append(button('Сохранить правки',async()=>{draft.steps=draft.steps.map((s,i)=>({...s,subject:inputs[i].subject.value,body:inputs[i].body.value,delay_seconds:i===0?0:Number(inputs[i].delay.value)*60}));await call('builder.edit',draft,builderId,current.revision);await render();}));
 if(['DRAFT','SIMULATED'].includes(current.state))actions.append(button('Проверить без отправки',async()=>{await call('builder.simulate',{},builderId,current.revision);await render();},'accent'));
 if(caps.includes('hub.manage')){
  if(current.state==='SIMULATED')actions.append(button('Согласовать этот план',async()=>{await call('builder.approve',{},builderId,current.revision);await render();},'accent'));
  if(['APPROVED','PARTIAL'].includes(current.state))actions.append(button(current.state==='PARTIAL'?'Проверить и продолжить':'Сохранить в CRM и Signal',async()=>{await call('builder.execute',{},builderId,current.revision);await render();},'accent'));
  if(['SAVED','PARTIAL'].includes(current.state)||(current.state==='CANCELLED'&&current.results.length))actions.append(button('Отменить подготовку',async()=>{await call('builder.compensate',{},builderId,current.revision);await render();}));
 }
 if(!['SAVED','CANCELLED','COMPENSATED'].includes(current.state))actions.append(button('Остановить',async()=>{await call('builder.cancel',{},builderId);await render();}));
 target.append(actions);
 if(current.simulation){
  const report=card('Проверка цепочки');
  const names={registration:'Регистрация',reminder_clock:'Интервалы между письмами',unsubscribe:'Отписка',human_handoff:'Передача человеку',delivery_failure:'Ошибка доставки',duplicate_registration:'Повторная регистрация',payment:'Оплата'};
  const values={COMPLETED:'Пройдено',STOPPED:'Цепочка остановлена',FAILED:'Ошибка обработана',DEDUPLICATED:'Дубль не создан',NOT_APPLICABLE:'В этой цепочке не используется'};
  for(const [key,result] of Object.entries(current.simulation.cases))report.append(el('p',(names[key]||'Проверка')+': '+(values[result.state]||'Проверено')));
  target.append(report);
 }
 for(const item of current.results){const c=card(item.service==='signal'?'Черновики писем в Signal':'Тестовая версия в CRM');if(item.url){const a=el('a','Посмотреть');a.href=item.url;a.target='_blank';a.rel='noopener';c.append(a);}target.append(c);}
 if(current.state==='GENERATING')timer=setTimeout(()=>{if(tab==='builder')render();},1500);
}

if(base?.startsWith('/api/'))boot();

async function pilot(target){
 target.append(el('h2','Проверка системы'));
 const options=[['','Без проверки отдельной цепочки']];
 if(caps.includes('builder.write')){
  const chains=await call('builder.list');
  for(const item of chains.items)options.push([item.id,item.title+' · '+statusLabel(item.state)]);
 }
 const [wrap,chain]=select('Цепочка',options,builderId||'');
 const current=el('section'),history=el('section');
 target.append(wrap,button('Проверить систему',async()=>{
  notify('Проверяем подключения…');
  const result=await call('pilot.run',chain.value?{builder_id:chain.value}:{});
  showPilotReport(current,result);
  notify('Проверка завершена.');
  await loadReports();
 },'accent'),current,history);
 async function loadReports(before){
  const result=await call('pilot.list',before?{before}:{});
  if(!before){history.replaceChildren(el('h2','Предыдущие проверки'));}
  for(const row of result.items){
   const date=new Date(row.created*1000).toLocaleString('ru-RU');
   history.append(button(date,async()=>showPilotReport(current,await call('pilot.get',{},row.id))));
  }
  history.querySelector('[data-more]')?.remove();
  if(result.has_more){const more=button('Показать ещё',async()=>loadReports(result.before));more.dataset.more='1';history.append(more);}
 }
 await loadReports();
}
function showPilotReport(target,result){
 const report=result.report;
 target.replaceChildren();
 const summary=card(report.preflight==='PASS'?'Проверенные подключения готовы':'Есть незавершённые проверки',
 'Полная проверка с отправками, оплатой и доступом к курсу пока не запускалась.');
 const download=button('Скачать отчёт',async()=>{
  const blob=new Blob([JSON.stringify(result,null,2)],{type:'application/json'});
  const url=URL.createObjectURL(blob),a=el('a');a.href=url;a.download='solo-pr-check-'+result.id+'.json';
  shadow.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
 });
 summary.append(el('p',new Date(result.created*1000).toLocaleString('ru-RU')),download);target.append(summary);
 const statuses={PASS:'Проверено',FAIL:'Ошибка',BLOCKED:'Требует внимания',NOT_RUN:'Не проверено',DEFERRED:'Отложено'};
 for(const item of report.checks){
  const block=card(item.title),badge=el('span',statuses[item.status]||'Не проверено','badge');
  if(['FAIL','BLOCKED'].includes(item.status))badge.classList.add('bad');
  block.append(badge);
  if(item.action)block.append(el('p',item.action));
  if(item.evidence.expired_running_leases)block.append(el('p','Заданий без актуального обработчика: '+item.evidence.expired_running_leases));
  if(item.evidence.generation_tested===false)block.append(el('p','Создание ответа в этой проверке не запускалось.','muted'));
  if(item.status!=='PASS')block.append(el('p','Ответственный: '+item.owner,'muted'));
  target.append(block);
 }
}
