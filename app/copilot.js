/** Shared G1 Web Component; all state/history comes through the native host BFF. */
export class SoloCopilot extends HTMLElement {
  constructor(){super();this.attachShadow({mode:'open'});this.cid=null;this.version=0;this.pending=null;this.timer=null;this.busy=false;this.validationError=null;this.wantOpen=false;}
  connectedCallback(){this.onEscape=e=>{if(e.key==='Escape'&&this.$('panel')&&!this.$('panel').hidden){e.preventDefault();e.stopPropagation();this.close();}};window.addEventListener('keydown',this.onEscape,true);this.onAuth=()=>this.boot();window.addEventListener('solo-copilot-auth-changed',this.onAuth);this.onLayout=e=>{this.workspaceLayout=e.detail||{};this.applyWorkspaceLayout();};window.addEventListener('solo-workspace-layout',this.onLayout);this.boot();}
  async boot(){
    const oldCsrf=this.meta?.csrf;
    const epoch=this.epoch=(this.epoch||0)+1;clearTimeout(this.timer);this.cid=null;this.pending=null;this.busy=false;this.version=0;this.validationError=null;this.accessDenied=false;this.shadowRoot.replaceChildren();this.workspaceRendered=false;
    this.base=this.getAttribute('data-base');if(!this.base?.startsWith('/api/'))return;
    try{const r=await fetch(this.base+'/meta',{credentials:'same-origin',cache:'no-store'});if(epoch!==this.epoch)return;if(!r.ok){this.wantOpen=false;this.shadowRoot.replaceChildren();return;}const meta=await r.json();if(epoch!==this.epoch)return;if(oldCsrf&&oldCsrf!==meta.csrf)this.wantOpen=false;this.meta=meta;if(!this.meta.enabled){this.shadowRoot.replaceChildren();return;}}catch{if(epoch===this.epoch)this.shadowRoot.replaceChildren();return;}
    this.workspaceProject=undefined;this.workspaceScopeUnavailable=false;this.workspaceRendered=false;this.render();this.applyWorkspaceLayout();this.workspaceRendered=true;await this.list();if(epoch===this.epoch&&this.wantOpen)this.open();
  }
  disconnectedCallback(){window.removeEventListener('keydown',this.onEscape,true);clearTimeout(this.timer);window.removeEventListener('solo-copilot-auth-changed',this.onAuth);window.removeEventListener('solo-workspace-layout',this.onLayout);}
  applyWorkspaceLayout(){
    const layout=this.workspaceLayout||window.soloWorkspaceLayout||{};
    this.setAttribute('data-layout',['hidden','overlay','pinned'].includes(layout.assistant)?layout.assistant:'overlay');
    this.setAttribute('data-theme',layout.theme==='night'?'night':'light');
    if(this.$('panel')&&layout.assistant==='pinned'&&window.innerWidth>=1280)this.open();
    if(this.$('panel')&&layout.assistant==='hidden')this.close();
    if(this.$('scope')&&layout.project_id!==this.workspaceProject){
      const previousScope=this.$('scope').value,wasUnavailable=this.workspaceScopeUnavailable;
      this.workspaceProject=layout.project_id;const match=this.meta.scopes.find(s=>s.id===layout.project_id);
      this.workspaceScopeUnavailable=!!layout.project_id&&!match;
      const nextScope=this.workspaceScopeUnavailable?'':match?.id||previousScope;
      // The desktop host publishes preferences asynchronously. A change from
      // an unset project to the already-selected scope must not reset a live
      // conversation or clear the busy flag of an in-flight create/send.
      if(nextScope===previousScope&&wasUnavailable===this.workspaceScopeUnavailable){this.activeScope=nextScope;this.controls();return;}
      this.scopeDrafts=this.scopeDrafts||new Map();if(previousScope)this.scopeDrafts.set(previousScope,this.$('text').value);
      this.$('scope').value=nextScope;this.activeScope=nextScope;this.$('text').value=this.scopeDrafts.get(nextScope)||'';
      if(this.workspaceRendered)this.epoch++;clearTimeout(this.timer);this.cid=null;this.pending=null;this.busy=false;this.$('messages').replaceChildren();this.controls();
      if(this.workspaceScopeUnavailable)this.status('Для выбранного проекта помощник ещё не подключён.');
      else if(this.workspaceRendered)this.list();
    }
    // Scope selection still comes exclusively from the host's permitted scope list.
  }
  async call(action,payload={}){
    if(this.workspaceScopeUnavailable)throw Error('Для выбранного проекта помощник ещё не подключён.');
    const epoch=this.epoch,scope=this.$('scope').value;
    const r=await fetch(this.base+'/request',{method:'POST',credentials:'same-origin',headers:{'content-type':'application/json','x-hub-csrf':this.meta.csrf},body:JSON.stringify({action,scope_id:scope,...payload})});
    if(epoch!==this.epoch)throw Error('Диалог обновился.');
    if(!r.ok){let detail='';try{const e=await r.json();detail=e.detail||e.code||'';}catch{}if([401,403].includes(r.status)){this.accessDenied=true;this.$('messages')?.replaceChildren();if(this.$('send'))this.controls();throw Error('Доступ изменился. Обновите страницу.');}const labels={model_selection_changed:'Модель изменилась. Откройте новый диалог и подтвердите выбор.',external_confirmation_required:'Подтвердите передачу учебной переписки OpenRouter.',external_cost_check_required:'Облачная модель остановлена до проверки расходов.',context_limit:'Вопрос и обязательные заметки слишком длинные. Сократите их.',synthetic_text_only:'Уберите личные данные, контакты и ключи.',secret_not_allowed:'Уберите пароль или секретный ключ из сообщения.',capacity_limit:'Очередь заполнена. Попробуйте чуть позже.',conversation_busy:'Дождитесь текущего ответа.',version_conflict:'Диалог обновился. Откройте его заново.',hub_disabled:'Помощник выключен.'};throw Error(labels[detail]||'Помощник временно недоступен. Попробуйте позже.');}
    const data=await r.json();if(epoch!==this.epoch)throw Error('Диалог обновился.');return data;
  }
  $(id){return this.shadowRoot.getElementById(id);}
  render(){this.shadowRoot.innerHTML=`<style>
  :host{font:15px/1.5 system-ui,sans-serif;color:#293d49}*{box-sizing:border-box}button,select,textarea{font:inherit}a{color:#8e4235;min-height:44px;min-width:44px;display:inline-flex;align-items:center;justify-content:center;text-decoration:none}a:focus-visible{outline:3px solid #daa520;outline-offset:2px}button{cursor:pointer;min-height:44px;border:1px solid #c9c4b8;border-radius:12px;padding:8px 14px;background:#fff;color:#293d49}button:disabled{opacity:.55;cursor:default}button:focus-visible,select:focus-visible,textarea:focus-visible{outline:3px solid #daa520;outline-offset:2px}.accent{background:#a65343;color:#fff;border-color:#a65343}#launch{position:fixed;right:18px;bottom:82px;z-index:75;box-shadow:0 6px 22px #293d4922}#panel{position:fixed;right:16px;top:18px;bottom:18px;width:min(410px,calc(100vw - 32px));z-index:85;background:#fdf5e6;border:1px solid #d5cbbd;border-radius:20px;box-shadow:0 14px 60px #293d4944;display:flex;flex-direction:column;overflow:hidden}#panel[hidden]{display:none}header{display:flex;gap:8px;align-items:center;padding:16px;border-bottom:1px solid #e0d7c8}header strong{flex:1;font-size:19px}small{color:#4b5d6c}.profile{padding:10px 16px;font-size:13px;background:#edf1e9}.tools{display:grid;grid-template-columns:1fr auto;gap:8px;padding:10px 16px}.tools label{grid-column:1/-1;font-size:12px}.tools label select{display:block}[hidden]{display:none!important}.tools select{width:100%;max-width:100%;min-width:0;padding:8px;border:1px solid #c9c4b8;border-radius:8px;background:#fff}#chats{grid-column:1/-1}#messages{flex:1;overflow:auto;padding:12px 16px;overscroll-behavior:contain}.message{white-space:pre-wrap;overflow-wrap:anywhere;border-radius:14px;background:white;padding:12px;margin:0 0 12px}.user{background:#e8eddf;margin-left:28px}.label{display:block;font-size:12px;color:#4b5d6c;margin-bottom:4px}form{padding:12px 16px 16px;border-top:1px solid #e0d7c8}textarea{width:100%;resize:vertical;min-height:76px;max-height:160px;padding:12px;border:1px solid #b7c0c5;border-radius:12px;background:#fff;color:#293d49}label.check{display:flex;align-items:flex-start;gap:8px;font-size:12px;margin:8px 0}.actions{display:flex;gap:8px;align-items:center}#status{padding:0 16px 8px;min-height:25px;font-size:13px;color:#4b5d6c}#status.error{color:#a12924}#cancel[hidden]{display:none}#panel.full{inset:12px;width:auto}button.close{font-size:20px}@media(max-width:600px){#panel{inset:0;width:100%;border-radius:0}#launch{bottom:86px;right:12px}}@media(prefers-reduced-motion:no-preference){#launch:hover{transform:translateY(-1px)}}
  :host([data-layout=hidden]){display:none}:host([data-layout=pinned]) #panel{box-shadow:none}:host([data-theme=night]) #panel{background:#22343f;color:#f0f3f2}:host([data-theme=night]) button,:host([data-theme=night]) textarea,:host([data-theme=night]) select{background:#17242d;color:#f0f3f2}:host([data-theme=night]) small{color:#bdcbd4}:host([data-theme=night]) .profile,:host([data-theme=night]) .message.assistant{background:#304754;color:#f0f3f2}:host([data-theme=night]) .message.user{background:#384d45;color:#f0f3f2}:host([data-theme=night]) a{color:#f0b5a5}:host([data-theme=night]) .accent{background:#934733;color:#fff}#panel .tools{min-width:0}#panel select{min-width:0;max-width:100%}</style><button id="launch" class="accent" aria-expanded="false" aria-controls="panel">Помощник</button><section id="panel" role="dialog" aria-label="Помощник Соло-PR" hidden><header><strong>Помощник</strong><a id="settings" aria-label="Настройки помощника">⚙</a><button id="wide" aria-label="Развернуть">↗</button><button id="close" class="close" aria-label="Закрыть">×</button></header><div class="profile" id="profile">Тестовый режим · только учебные примеры</div><div class="tools"><select id="scope" aria-label="Проект"></select><button id="new">Новый</button><label id="model-control" hidden>Модель проекта<select id="model" aria-label="Модель"></select></label><select id="chats" aria-label="Диалоги"></select></div><div id="messages" aria-live="polite" aria-label="История диалога"></div><div id="status" role="status"></div><form><textarea id="text" aria-label="Вопрос помощнику" maxlength="200" placeholder="Например: придумай короткое приветствие для учебного курса"></textarea><label class="check" id="confirmation"><input id="confirmed" type="checkbox"><span id="confirmation-label">Это учебный пример без личных данных и ключей</span></label><div class="actions"><button class="accent" id="send" type="submit">Отправить</button><button id="cancel" type="button" hidden>Остановить</button></div></form></section>`;
    this.$('settings').href=this.meta.management_url||this.base+'/admin';
    for(const s of this.meta.scopes){const o=document.createElement('option');o.value=s.id;o.textContent=s.name;this.$('scope').append(o);}
    this.$('launch').onclick=()=>this.open();this.$('close').onclick=()=>this.close();this.$('wide').onclick=()=>this.$('panel').classList.toggle('full');
    this.shadowRoot.querySelector('form').onsubmit=e=>{e.preventDefault();this.send();};
    this.$('confirmed').onchange=()=>{if(this.$('confirmed').checked){this.validationError=null;this.status('');}};
    this.$('text').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();this.send();}};
    this.$('model').onchange=()=>this.chooseModel();this.$('new').onclick=()=>this.fresh();this.$('scope').onchange=()=>{this.scopeDrafts=this.scopeDrafts||new Map();if(this.activeScope)this.scopeDrafts.set(this.activeScope,this.$('text').value);this.activeScope=this.$('scope').value;this.$('text').value=this.scopeDrafts.get(this.activeScope)||'';this.epoch++;clearTimeout(this.timer);this.cid=null;this.pending=null;this.$('messages').replaceChildren();this.list();};this.$('chats').onchange=()=>{this.cid=this.$('chats').value;this.refresh();};
    this.$('cancel').onclick=async()=>{try{if(this.pending)await this.call('cancel',{conversation_id:this.cid,job_id:this.pending});await this.refresh();}catch(e){this.status(e.message,true);}};
    this.shadowRoot.onkeydown=e=>{if(e.key==='Escape')this.close();if(e.key==='Tab'&&!this.$('panel').hidden&&(this.getAttribute('data-layout')!=='pinned'||innerWidth<1280)){const xs=[...this.$('panel').querySelectorAll('button,textarea,select,input,a[href]')].filter(x=>!x.disabled&&!x.hidden);const first=xs[0],last=xs.at(-1),active=this.shadowRoot.activeElement;if(e.shiftKey&&active===first){e.preventDefault();last.focus();}else if(!e.shiftKey&&active===last){e.preventDefault();first.focus();}}};
  }
  status(text,error=false){if(this.validationError&&!error){text=this.validationError;error=true;}if(!this.$('status'))return;this.$('status').textContent=text;this.$('status').classList.toggle('error',error);}
  open(){this.wantOpen=true;this.$('panel').hidden=false;this.$('launch').setAttribute('aria-expanded','true');this.$('text').focus();if(this.cid&&!this.pending){const epoch=this.epoch;this.busy=true;this.controls();this.refresh().finally(()=>{if(epoch===this.epoch){this.busy=false;this.controls();}});}}
  close(){const detach=this.wantOpen&&this.getAttribute('data-layout')==='pinned';this.wantOpen=false;if(detach)window.dispatchEvent(new CustomEvent('solo-workspace-assistant-close'));this.$('panel').hidden=true;this.$('launch').setAttribute('aria-expanded','false');this.$('launch').focus();}
  modelName(name){return {'llama3.2:1b':'Llama 3.2 1B','llama3.2:3b':'Llama 3.2 3B','google/gemma-4-31b-it:free':'Gemma 4 31B · OpenRouter','nvidia/nemotron-3.5-lightning:free':'Nemotron Lightning · OpenRouter'}[name]||name;}
  async list(keepBusy=false){
    const epoch=this.epoch;this.busy=true;this.controls();
    try{
      const state=await this.call('workspace',{payload:{op:'status',data:{}}});
      if(this.model!==state.model)this.$('confirmed').checked=false;
      this.model=state.model;this.external=state.external_enabled===true;this.production=state.data_class==='production';
      this.$('confirmation').hidden=this.production;this.$('text').maxLength=this.production?2000:200;
      this.$('text').placeholder=this.production?'Что нужно сделать?':'Например: придумай короткое приветствие для учебного курса';
      this.$('profile').textContent=this.production?this.modelName(this.model):'Тестовый режим · '+this.modelName(this.model);
      this.$('confirmation-label').textContent=this.external?'Разрешаю передачу учебной переписки OpenRouter. Личных данных и ключей нет.':'Это учебный пример без личных данных и ключей';
      const manage=state.capabilities.includes('hub.manage');this.$('model-control').hidden=!manage;
      if(manage){
        const catalog=await this.call('workspace',{payload:{op:'models.list',data:{}}});this.catalog=catalog.items;
        this.$('model').replaceChildren();for(const m of this.catalog){const o=document.createElement('option');o.value=m.name;o.textContent=this.modelName(m.name);this.$('model').append(o);}this.$('model').value=this.model;
      }
      const r=await this.call('list');this.$('chats').replaceChildren();
      for(const c of r.items){const o=document.createElement('option');o.value=c.id;o.textContent='Диалог · '+new Date(c.created*1000).toLocaleString('ru-RU');this.$('chats').append(o);}
      this.cid=r.items[0]?.id||null;if(this.cid)await this.refresh();else{this.$('messages').replaceChildren();this.version=0;this.status('');}
    }catch(e){if(epoch===this.epoch)this.status(e.message,true);}finally{if(epoch===this.epoch){this.busy=keepBusy;this.controls();}}
  }
  async chooseModel(){
    if(this.busy||this.pending){this.$('model').value=this.model;return;}
    const selected=this.$('model').value,item=this.catalog?.find(x=>x.name===selected);if(!item||selected===this.model)return;
    const epoch=this.epoch;this.busy=true;this.controls();this.$('model').disabled=true;
    try{
      const current=await this.call('workspace',{payload:{op:'settings.get',data:{}}});
      await this.call('workspace',{payload:{op:'settings.save',expected_revision:current.revision,data:{...current.spec,fixed_model:selected,default_agent_id:null,local_only:!item.external,external_enabled:item.external,mode:item.external?'free-only':'local-only'}}});
      const created=await this.call('create');await this.list(true);this.cid=created.id;this.$('chats').value=created.id;await this.refresh();this.$('text').focus();
    }catch(e){this.$('model').value=this.model;this.status(e.message,true);}finally{if(epoch===this.epoch){this.busy=false;this.controls();}}
  }
  controls(){for(const id of ['scope','chats','new','send','model'])if(this.$(id))this.$(id).disabled=this.busy||!!this.pending||!!this.accessDenied||!!this.workspaceScopeUnavailable;}
  async fresh(){
    if(this.busy||this.pending)return;const epoch=this.epoch;this.busy=true;this.controls();
    try{const r=await this.call('create');await this.list(true);this.cid=r.id;this.$('chats').value=r.id;await this.refresh();this.$('text').focus();}
    catch(e){this.status(e.message,true);}
    finally{if(epoch===this.epoch){this.busy=false;this.controls();}}
  }
  async refresh(){if(!this.cid)return;clearTimeout(this.timer);const cid=this.cid;try{const r=await this.call('history',{conversation_id:cid});if(cid!==this.cid)return;this.version=r.version;this.$('messages').replaceChildren();for(const m of r.messages){const block=document.createElement('div');block.className='message '+(m.role==='user'?'user':'assistant');const label=document.createElement('span');label.className='label';label.textContent=m.role==='user'?'Вы':'Помощник';const text=document.createTextNode(m.content);block.append(label,text);if(m.role==='assistant')this.addAction(m,block);this.$('messages').append(block);}this.$('messages').scrollTop=this.$('messages').scrollHeight;this.pending=r.jobs.find(j=>['CREATED','RUNNING'].includes(j.state))?.id||null;this.controls();this.$('cancel').hidden=!this.pending;if(this.pending){this.status('Готовлю ответ…');this.timer=setTimeout(()=>this.refresh(),1200);}else{const last=r.jobs[0];this.status(last&&last.state==='FAILED'?'Ответ не получен. Можно отправить новый вопрос.':last?.state==='CANCELLED'?'Ответ остановлен.':'',last?.state==='FAILED');}}catch(e){this.status(e.message,true);}}
  addAction(message,block){
    if(!this.production||this.base!=='/api/crm/ai')return;
    const match=message.content.match(/```json\s*([\s\S]*?)```/);if(!match)return;
    let value;try{value=JSON.parse(match[1])}catch{return}
    if(value.tool!=='campaign.prepare'||Object.keys(value).some(k=>!['tool','title','text','channel'].includes(k))||typeof value.title!=='string'||value.title.length>200||typeof value.text!=='string'||value.text.length>4000||!['email','telegram'].includes(value.channel))return;
    const button=document.createElement('button');button.textContent='Подготовить кампанию';button.type='button';block.append(document.createElement('br'),button);
    button.onclick=async()=>{
      const scope=this.$('scope').value,cid=this.cid,epoch=this.epoch;if(this.workspaceScopeUnavailable||scope!==this.workspaceProject){this.status('Выберите тот же проект в рабочем кабинете.',true);return}
      const digest=new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode([scope,cid,message.seq||'',message.content].join(':'))));const hex=[...digest].map(n=>n.toString(16).padStart(2,'0')).join('');const key=hex.slice(0,8)+'-'+hex.slice(8,12)+'-'+hex.slice(12,16)+'-'+hex.slice(16,20)+'-'+hex.slice(20,32);
      button.disabled=true;const done=e=>{if(e.detail?.request_id!==key)return;window.removeEventListener('solo-workspace-action-result',done);button.disabled=false;if(this.epoch!==epoch)return;
        const receipt=e.detail;if(receipt.state==='prepared'&&receipt.object?.id){this.status('Черновик сохранён. Получателей и текст можно проверить в Кампаниях.');const a=document.createElement('a');a.textContent='Открыть кампанию';a.href='/crm/?project='+encodeURIComponent(scope)+'&campaign='+encodeURIComponent(receipt.object.id)+'#campaigns';block.append(a)}
        else this.status(receipt.message||'Заполните недостающие данные в форме кампании.',receipt.state==='failed');};
      window.addEventListener('solo-workspace-action-result',done);
      window.dispatchEvent(new CustomEvent('solo-workspace-prepare-campaign',{detail:{...value,scope_id:scope,request_id:key}}));
      setTimeout(()=>{window.removeEventListener('solo-workspace-action-result',done);button.disabled=false},30000);
    };
  }
  async send(){if(this.busy||this.pending)return;const epoch=this.epoch;const text=this.$('text').value.trim();if(!text)return;if(!this.production&&!this.$('confirmed').checked){this.validationError='Подтвердите, что это учебный пример.';this.status(this.validationError,true);this.$('confirmed').focus();return;}this.validationError=null;this.busy=true;this.controls();try{if(!this.cid){const r=await this.call('create');this.cid=r.id;this.version=0;}await this.call('message',{conversation_id:this.cid,payload:{text,version:this.version,request_key:crypto.randomUUID(),synthetic_confirmed:!this.production&&this.$('confirmed').checked,expected_model:this.model,external_confirmed:!this.production&&this.external&&this.$('confirmed').checked}});this.$('text').value='';await this.refresh();}catch(e){this.status(e.message,true);}finally{if(epoch===this.epoch){this.busy=false;this.controls();}}}
}
export function install({base}){if(!customElements.get('solo-copilot'))customElements.define('solo-copilot',SoloCopilot);if(document.querySelector('solo-copilot'))return;const el=document.createElement('solo-copilot');el.setAttribute('data-base',base);document.body.append(el);}
const script=document.querySelector('script[data-solo-copilot]');if(script)install({base:script.dataset.base});
