"""Host-only stdin bridge; never mounted as an HTTP route or Docker socket."""
import json,sys
from app.db import Session
from app import backup_service as service,auth,secret_box
from app.db import now
from app.backup_models import BackupRun
from sqlalchemy import select

def main():
    body=json.load(sys.stdin);action=body['action']
    with Session.begin() as db:
        if action=='claim':
            auth.cache.setex('backup-agent:heartbeat',180,now().isoformat());result=service.claim(db)
        elif action=='heartbeat':
            auth.cache.setex('backup-agent:heartbeat',180,now().isoformat());result={'alive':True}
        elif action=='reconcile':
            result={'interrupted':0}
            # Called only after the sole host agent has acquired its OS lock.
            for row in db.scalars(select(BackupRun).where(BackupRun.state=='running')):
                row.state='unknown';row.finished_at=now();row.error_code='agent_interrupted';result['interrupted']+=1
        elif action=='finish':result=service.finish(db,body['id'],body['lease_id'],body['state'],body.get('summary',{}),body.get('error'))
        elif action=='oauth_refresh':
            row=service.plan(db);token=body['token'];result={'saved':False}
            if row.revision==body['plan_revision']:
                values=service.credentials_for(row)
                for k in ['access_token','refresh_token']:
                    value=token.get(k)
                    if isinstance(value,str) and value and len(value)<=20000 and not any(ord(c)<32 for c in value):values[k]=value
                row.secrets_blob=secret_box.encrypt_mapping(values);result={'saved':True}
        else:raise ValueError('Unknown bridge action')
    print(json.dumps(result,default=str))
if __name__=='__main__':main()
