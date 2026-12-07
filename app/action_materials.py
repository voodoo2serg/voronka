"""Freeze material references before publication, preserving the existing delivery cache."""
import copy

from fastapi import HTTPException

from app import media_bridge,signal_media
from app.db import Connection


def prepare_materials(db,chain,admin):
    nodes=copy.deepcopy(chain.nodes)
    for node in nodes:
        cfg=node.get('config') or {};node['config']=cfg
        connection_id=cfg.get('connection_id')
        if connection_id:
            connection=db.get(Connection,connection_id)
            if not connection or not connection.active or connection.project_id!=chain.project_id:
                raise HTTPException(422,'Выберите действующее подключение своего проекта')
            if admin.role!='owner' and connection_id not in admin.connection_ids:
                raise HTTPException(403,'Подключение шага недоступно')
            if node['kind'] in {'email','telegram'} and connection.platform!=node['kind']:
                raise HTTPException(422,'Подключение не соответствует каналу шага')
        asset_id=node.get('media_asset_id')
        if not asset_id:continue
        try:
            material=signal_media.catalog_request(chain.project_id,asset_id=asset_id)
            if material.get('project_id')!=chain.project_id or material.get('status')!='ready':
                raise HTTPException(409,'Материал недоступен проекту')
            expected=cfg.get('material_revision')
            if expected is not None and expected!=material['revision']:
                raise HTTPException(409,'Материал изменился — выберите актуальную версию')
            cfg['material_revision']=material['revision']
            if material.get('body_text') and not cfg.get('body') and not cfg.get('text'):
                cfg['body']=material['body_text']
            if material.get('content_type','').startswith(('image/','video/','audio/')) or material.get('kind')=='file':
                if not connection_id:raise HTTPException(422,'Выберите подключение для доставки файла')
                if connection.platform=='email':raise HTTPException(422,'Для email используйте текст; закрытый файл можно открыть по ссылке из кабинета')
                asset,_=media_bridge.ensure_voronka_asset_from_signal(db,signal_asset_id=asset_id,
                    connection_ids=[connection_id],name=material.get('title'),communication_ref='chain:'+chain.id+':'+str(chain.revision))
                cfg['delivery_asset_id']=asset.id;cfg['delivery_asset_kind']=asset.kind
            signal_media.catalog_request(chain.project_id,asset_id=asset_id,operation='uses',payload={
                'consumer':'chain','reference':chain.id+':'+asset_id+':'+str(material['revision']),'label':chain.name,'revision':material['revision']})
        except signal_media.SignalMediaError as exc:
            raise HTTPException(exc.status_code if exc.status_code in {404,409} else 503,'Не удалось закрепить выбранный материал') from exc
    return nodes
