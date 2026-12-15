"""Compile the visual action list into the existing immutable Run/Outbox graph."""
import math

from app.graph import secure_url, validate_graph


def compile_actions(nodes):
    if not nodes:
        raise ValueError('Добавьте хотя бы один шаг')
    ids={n['id'] for n in nodes}
    if len(ids)!=len(nodes) or any(n['id']=='finish' and n['kind']!='finish' for n in nodes):
        raise ValueError('Номера шагов должны быть уникальны; finish используется для завершения')
    web_keys={(n.get('config') or {}).get('key') or 'q_'+n['id'] for n in nodes if n['kind']=='survey' and (n.get('config') or {}).get('survey_mode')=='web'}
    if any(n['kind']=='condition' and (n.get('config') or {}).get('key') in web_keys for n in nodes):
        raise ValueError('Условие по ответу доступно для вопроса в Telegram; веб-форма сохраняет ответы отдельно')
    graph={};entry={}
    for node in nodes:
        config=node.get('config') or {};raw=config.get('wait_minutes',0)
        try:minutes=float(raw or 0)
        except (ValueError,TypeError):raise ValueError('Пауза задаётся числом минут') from None
        if not math.isfinite(minutes) or not 0<=minutes<=43200:raise ValueError('Пауза: от 0 до 43 200 минут')
        prefix='delay:'+node['id'];entry[node['id']]=prefix if minutes>0 and node['kind']!='wait' else node['id']
        if prefix in ids:raise ValueError('Недопустимый номер шага')
        if entry[node['id']]==prefix:graph[prefix]={'type':'wait','seconds':max(1,int(minutes*60)),'next':node['id']}
    def target(value):
        if value=='finish':return 'finish'
        if value not in ids:raise ValueError('Переход ведёт к отсутствующему шагу')
        return entry[value]
    for index,node in enumerate(nodes):
        cfg=node.get('config') or {};kind=node['kind'];title=node.get('title') or 'Сообщение';nxt=target(cfg.get('next') or (nodes[index+1]['id'] if index+1<len(nodes) else 'finish'))
        if kind=='finish':value={'type':'finish','text':title[:160]}
        elif kind=='condition':value={'type':'condition','key':cfg.get('key'),'equals':cfg.get('equals',True),'yes':target(cfg.get('yes')),'no':target(cfg.get('no'))}
        elif kind=='operator_pause':value={'type':'operator_pause','text':title[:160],'next':nxt}
        elif kind=='wait':
            raw=float(cfg['wait_minutes'])*60 if cfg.get('wait_minutes') is not None else cfg.get('seconds',60)
            try:seconds=int(raw)
            except (TypeError,ValueError,OverflowError):raise ValueError('Пауза задаётся числом') from None
            value={'type':'wait','seconds':seconds,'next':nxt,'cancel_on_reply':cfg.get('cancel_on_reply',False)}
            if cfg.get('on_reply'):value['on_reply']=target(cfg['on_reply'])
        elif kind=='survey' and cfg.get('survey_mode')=='web':
            link=cfg.get('url')
            if not secure_url(link):raise ValueError('Шаг «'+title+'»: выберите HTTPS-ссылку на форму опроса')
            value={'type':'text','text':str(cfg.get('body') or title),'buttons':[{'text':'Пройти опрос','url':link}],'next':nxt,'subject':title}
        elif kind=='survey':
            if cfg.get('survey_mode','inline')!='inline':raise ValueError('Выберите формат опроса: Telegram или форма сайта')
            key=cfg.get('key') or 'q_'+node['id'];question=str(cfg.get('question') or cfg.get('body') or title);options=cfg.get('options') if isinstance(cfg.get('options'),list) else ['Да','Нет']
            # A visual survey step is one question. Store its actual answer under
            # the selected key, so a following condition compares the answer,
            # rather than the completion flag of the multi-question survey node.
            value={'type':'question','key':key,'text':question,'options':options,'next':nxt}
        else:
            text=str(cfg.get('body') or cfg.get('text') or cfg.get('question') or title)
            value={'type':'text','text':text,'next':nxt}
            if kind in {'payment','code'}:
                link=cfg.get('url') or cfg.get('payment_url') or cfg.get('access_url')
                if not secure_url(link):raise ValueError('Шаг «'+title+'»: выберите готовую HTTPS-ссылку на оплату или доступ')
                value['buttons']=[{'text':'Оплатить' if kind=='payment' else 'Открыть доступ','url':link}]
            if kind in {'email','telegram'}:value['delivery_channel']=kind
            if cfg.get('connection_id'):value['delivery_connection_id']=cfg['connection_id']
            if cfg.get('from_vault_id') and kind=='email':value['delivery_vault_id']=cfg['from_vault_id']
            value['subject']=str(cfg.get('subject') or title)
            if cfg.get('delivery_asset_id'):
                value['type']=cfg.get('delivery_asset_kind') or 'document';value['asset_id']=cfg['delivery_asset_id']
        graph[node['id']]=value
    referenced={x for value in graph.values() for k,x in value.items() if k in {'next','yes','no','on_reply'}}
    if 'finish' in referenced and 'finish' not in graph:graph['finish']={'type':'finish','text':'Готово'}
    result={'start':entry[nodes[0]['id']],'nodes':graph,'meta':{'source':'action-chain-r3'}}
    validate_graph(result)
    return result
