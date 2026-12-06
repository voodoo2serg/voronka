"""Short native-write lease plus a fresh check against the durable desired revision."""
from contextlib import contextmanager
import hashlib
import os
import uuid
import redis
from fastapi import HTTPException
from app.platform_policy import read_policy, mode


@contextmanager
def revision_guard(command, service):
    revision=command.get('assignmentRevision')
    if revision is None:
        yield
        return
    if type(revision) is not int or revision<1 or mode()!='enforce':
        raise HTTPException(422,'Неверная версия назначения или режим проверки')
    target=command['target']
    key='platform-write:'+service+':'+hashlib.sha256((target['issuer']+'\0'+target['subject']).encode()).hexdigest()
    token=str(uuid.uuid4())
    try:
        cache=redis.Redis.from_url(os.environ['REDIS_URL'],socket_connect_timeout=3,socket_timeout=3)
        acquired=cache.set(key,token,nx=True,ex=120)
    except Exception:
        raise HTTPException(503,'Очередь назначения прав временно недоступна') from None
    if not acquired:
        raise HTTPException(409,'Предыдущее назначение ещё выполняется')
    try:
        current=read_policy(target['issuer'],target['subject'],service,allow_denied=True)
        if not current or current['revision']!=revision:
            raise HTTPException(409,'Назначение заменено новой версией')
        yield
    finally:
        try:
            cache.eval("if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end",1,key,token)
        except Exception:
            # Never release another worker's lease; this one expires by itself.
            pass
