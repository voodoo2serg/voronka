"""Private staff UI on the existing bot, with actor-bound expiring callbacks."""
import os,secrets
from datetime import timedelta
from sqlalchemy import select
from fastapi import HTTPException
from app.db import Outbox, Project, now
from app.crm_models import Person
from app.crm_service import uid
from app import inbox_service
from .auth import projects, binding_actor
from .models import Item
from .service import get_item, assign


def say(db,binding,text,choices=None,url=None):
    payload={'type':'text','text':text[:4000], '_capture_staff_binding':binding.id}
    if choices: payload['choices']=[{'text':label,'data':value} for label,value in choices]
    if url: payload['buttons']=[{'text':'Открыть в CRM','url':url}]
    db.add(Outbox(id=uid(),connection_id=binding.connection_id,chat_id=str(binding.telegram_id),payload=payload))


def context(binding,**values):
    continuation=(binding.context or {}).get('continuation')
    binding.context={'nonce':secrets.token_hex(4),'expires_at':(now()+timedelta(minutes=30)).isoformat(),**values}
    if continuation: binding.context={**binding.context,'continuation':continuation}
    return binding.context


def choice(binding,action):
    return 'sc:'+binding.context['nonce']+':'+action


def crm_url(row=None):
    base=os.getenv('CRM_PUBLIC_URL','https://crm.solo-pr.ru').rstrip('/')
    return base+'/crm/#activity'+('?capture='+row.id if row else '?capture=queue')


def menu(db,b):
    actor=binding_actor(db,b);context(b,action='menu')
    p=db.get(Project,b.project_id) if b.project_id in projects(db,actor,b.connection_id) else None
    say(db,b,'Рабочий режим · '+(p.name if p else 'Выберите проект'),[
        ('Выбрать проект',choice(b,'projects')),('Разобрать пересылки',choice(b,'queue')),('Завершить пакет',choice(b,'finish')),('Режим участника',choice(b,'off'))],crm_url())


def project_menu(db,b,item=None):
    actor=binding_actor(db,b);allowed=projects(db,actor,b.connection_id)
    context(b,action='project',item_id=item.id if item else None,revision=item.revision if item else None)
    say(db,b,'Куда сохранять пересылки?',[(db.get(Project,p).name,choice(b,'p:'+p)) for p in allowed[:30]])


def item_menu(db,b,row):
    context(b,action='item',item_id=row.id,revision=row.revision)
    if row.state=='saved':
        person=db.get(Person,row.person_id);project=db.get(Project,row.project_id)
        text='Сохранено · '+person.display_name+' · '+project.name
        actions=[('Другой клиент','clients'),('Другой проект','projects'),('Изменить направление','direction'),('Добавить комментарий','note'),('Продолжить этому клиенту','continue')]
    else:
        text='Сообщение принято. '+('Выберите проект.' if not row.project_id else 'Кому сохранить?')
        actions=[('Выбрать клиента','clients'),('Новый контакт','new'),('Выбрать проект','projects'),('Это наш ответ','out'),('Отменить','cancel')]
    # Item links remain usable after a later forwarding replaced the current dialog.
    say(db,b,text,[(label,choice(b,act)) for label,act in actions],crm_url(row))


def client_menu(db,b,row,q='',offset=0):
    actor=binding_actor(db,b)
    if not row.project_id:return project_menu(db,b,row)
    expr=inbox_service.person_scope(db,actor)
    query=select(Person).where(expr)
    if q: query=query.where(Person.display_name.ilike('%'+q.replace('%','').replace('_','')+'%'))
    people=list(db.scalars(query.order_by(Person.display_name,Person.id).offset(offset).limit(7)))
    prior_direction=(b.context or {}).get('direction',row.direction)
    context(b,action='search',item_id=row.id,revision=row.revision,q=q,offset=offset,direction=prior_direction)
    actions=[(p.display_name or 'Без имени',choice(b,'c:'+p.id)) for p in people[:6]]
    if len(people)>6:actions.append(('Ещё',choice(b,'more')))
    actions.extend([('Новый контакт',choice(b,'new')),('Отмена',choice(b,'cancel'))])
    say(db,b,'Выберите клиента или напишите его имя для поиска.',actions)


def handle_callback(db,b,data):
    actor=binding_actor(db,b);ctx=b.context or {}
    parts=data.split(':',2)
    if len(parts)!=3 or parts[1]!=ctx.get('nonce') or str(ctx.get('expires_at',''))<now().isoformat():
        say(db,b,'Кнопка устарела. Откройте нужную пересылку в CRM или отправьте /crm.',url=crm_url());return
    action=parts[2]
    row=get_item(db,actor,ctx['item_id'],True) if ctx.get('item_id') else None
    if row and row.revision!=ctx.get('revision'):
        say(db,b,'Пересылка уже изменилась. Показываю актуальное состояние.');item_menu(db,b,row);return
    if action=='queue':say(db,b,'Неразобранные сообщения и история — в CRM.',url=crm_url());return
    if action=='off':b.work_mode=False;b.context={};say(db,b,'Режим участника. Для пересылок в CRM отправьте /crm.');return
    if action=='finish':b.context={};say(db,b,'Пакет завершён. Следующая пересылка будет разобрана отдельно.');return
    if action=='projects':return project_menu(db,b,row)
    if action.startswith('p:'):
        p=action[2:]
        if p not in projects(db,actor,b.connection_id):raise HTTPException(404,'Проект недоступен')
        b.project_id=p
        if row:
            if row.state=='saved':assign(db,actor,row,project_id=p,person_id=row.person_id,direction=row.direction)
            else:row.project_id=p;row.revision+=1;row.state='needs_assignment'
            return item_menu(db,b,row)
        return menu(db,b)
    if not row:return menu(db,b)
    if action=='clients':return client_menu(db,b,row)
    if action=='more':return client_menu(db,b,row,ctx.get('q',''),ctx.get('offset',0)+6)
    if action in ('out','direction'):
        context(b,action='direction',item_id=row.id,revision=row.revision)
        say(db,b,'Кто кому пишет?',[('Клиент → нам',choice(b,'d:inbound')),('Мы → клиенту',choice(b,'d:outbound'))]);return
    if action.startswith('d:'):
        direction=action[2:]
        if direction not in ('inbound','outbound'):raise HTTPException(422,'Выберите направление')
        if row.state=='saved':assign(db,actor,row,project_id=row.project_id,person_id=row.person_id,direction=direction);return item_menu(db,b,row)
        row.direction=direction;row.revision+=1
        return client_menu(db,b,row)
    if action.startswith('c:'):
        assign(db,actor,row,project_id=row.project_id,person_id=action[2:],direction=ctx.get('direction',row.direction))
        return item_menu(db,b,row)
    if action=='new':
        if not row.project_id:return project_menu(db,b,row)
        context(b,action='name',item_id=row.id,revision=row.revision,direction=ctx.get('direction',row.direction))
        say(db,b,'Напишите имя нового контакта. Телефон и email необязательны.');return
    if action=='note' and row.state=='saved':
        context(b,action='note',item_id=row.id,revision=row.revision);say(db,b,'Напишите внутренний комментарий. Клиенту он не отправится.');return
    if action=='continue' and row.state=='saved':
        b.context={**b.context,'continuation':{'person_id':row.person_id,'project_id':row.project_id,'direction':row.direction,'expires_at':(now()+timedelta(minutes=30)).isoformat()}}
        say(db,b,'Следующие пересылки сохранятся этому клиенту. Чтобы закончить, отправьте /crm_done.');return
    if action=='cancel' and row.state!='saved':
        row.state='cancelled';row.revision+=1;b.context={};say(db,b,'Сохранение отменено. Запись приёма остаётся в CRM.');return


def handle_text(db,b,text):
    actor=binding_actor(db,b);ctx=b.context or {}
    if not ctx.get('item_id') or str(ctx.get('expires_at',''))<now().isoformat():return False
    row=get_item(db,actor,ctx['item_id'],True)
    if row.revision!=ctx.get('revision'):item_menu(db,b,row);return True
    if ctx.get('action')=='search':client_menu(db,b,row,text.strip()[:200]);return True
    if ctx.get('action')=='name':
        assign(db,actor,row,project_id=row.project_id,name=text.strip(),direction=ctx.get('direction',row.direction));item_menu(db,b,row);return True
    if ctx.get('action')=='note' and row.state=='saved':
        if not text.strip():raise HTTPException(422,'Введите комментарий')
        t=inbox_service.get_ticket(db,actor,row.ticket_id,True)
        inbox_service.append(db,person_id=t.person_id,project_id=t.project_id,category=t.category,topic=t.topic,subject=t.subject,
            source_key='capture-note:'+row.id+':'+ctx['nonce'],source_type='staff_note',source_id=str(actor.telegram_id),direction='internal',channel='internal',body=text,ticket=t)
        row.revision+=1;item_menu(db,b,row);return True
    return False
