#!/usr/bin/env python3
"""Narrow host backup agent. No shell, Docker socket in CRM, or production restore.

restic provides authenticated encryption and recoverable snapshots. rclone is
only the transport to the owner's Yandex Disk or an explicitly pinned SFTP host.
"""
from __future__ import annotations
import datetime,fcntl,hashlib,ipaddress,json,os,pathlib,re,shutil,socket,sqlite3,subprocess,tempfile,time,threading

STATE=pathlib.Path('/var/lib/solo-pr-backups')
CRM='voronka-api-1'
PG_TARGETS={'crm':['voronka-db-1'],'signal':['signal-signal-db-1','signal-media-db-1'],'lms':['lms_end-learning-db-1','lms_end-db-1'],'identity':['lms_end-learning-db-1']}
CONTAINERS={'crm':['voronka-api-1'],'site':['solo_pr-community-1'],'signal':['signal-signal-api-1','signal-media-registry-1','signal-media-minio-1'],'lms':['lms_end-api-1','lms_end-openolat-1','portal-portal-1'],'identity':['lms_end-keycloak-1'],'media':['voronka-api-1','signal-signal-api-1','signal-media-minio-1','lms_end-openolat-1']}
MEDIA_DESTINATIONS={'/data/media','/var/lib/signal/media','/bitnami/minio/data','/minio-data','/data/openolat','/var/olat/olatdata','/opt/openolat/olatdata','/usr/local/tomcat/olatdata'}

class BackupError(Exception):pass
def run(args,*,check=True,**kwargs):
    r=subprocess.run(args,capture_output=True,**kwargs)
    if check and r.returncode:raise BackupError('operation_failed')
    return r
def inspect(name):return json.loads(run(['docker','inspect',name]).stdout)[0]
def bridge(body):
    r=run(['docker','exec','-i',CRM,'python','-m','app.backup_bridge'],input=json.dumps(body).encode())
    return json.loads(r.stdout)
def safe_id(value):
    if not re.fullmatch(r'[a-f0-9-]{36}',value):raise BackupError('invalid_run')
    return value

def staging(job):
    root=STATE/'staging'/safe_id(job['run']['id']);root.mkdir(mode=0o700,parents=True,exist_ok=False)
    return root

def capture_sources(job,root):
    scopes=set(job['settings']['scopes']);databases=root/'databases';databases.mkdir(mode=0o700)
    manifest={'created_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'run':job['run']['id'],'scopes':sorted(scopes),'databases':[],'files':[],'consistency':'Per-service online snapshots; not a distributed transaction'}
    targets=sorted(set(n for scope in scopes for n in PG_TARGETS.get(scope,[])))
    for name in targets:
        c=inspect(name);env=dict(x.split('=',1) for x in c['Config']['Env'] if '=' in x);user=env.get('POSTGRES_USER','postgres')
        names=run(['docker','exec',name,'psql','-U',user,'-d','postgres','-Atc',"SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres'"]).stdout.decode().splitlines()
        for db in names:
            if not re.fullmatch(r'[A-Za-z0-9_]+',db):raise BackupError('invalid_database_name')
            if db=='keycloak' and 'identity' not in scopes:continue
            if db!='keycloak' and name=='lms_end-learning-db-1' and 'lms' not in scopes:continue
            dump=databases/(name+'-'+db+'.dump')
            with dump.open('wb') as f:
                p=subprocess.run(['docker','exec',name,'pg_dump','-U',user,'-Fc',db],stdout=f,stderr=subprocess.PIPE)
            if p.returncode:raise BackupError('database_dump_failed')
            with dump.open('rb') as f:run(['docker','exec','-i',name,'pg_restore','--list'],stdin=f)
            with dump.open('rb') as f:digest=hashlib.file_digest(f,'sha256').hexdigest()
            manifest['databases'].append({'file':dump.name,'sha256':digest,'bytes':dump.stat().st_size})
    paths=[str(root)];private=root/'configuration';private.mkdir(mode=0o700)
    captured=[]
    for name in sorted(set(n for scope in scopes for n in CONTAINERS.get(scope,[]))):
        c=inspect(name);captured.append(c)
        for mount in c['Mounts']:
            dest=mount['Destination'];source=pathlib.Path(mount['Source'])
            if 'media' in scopes and (dest in MEDIA_DESTINATIONS or (name=='signal-media-minio-1' and mount['Type']=='volume')):
                if source.is_symlink() or not source.is_dir():raise BackupError('invalid_media_mount')
                paths.append(str(source))
            if name==CRM and dest=='/run/voronka':paths.append(str(source))
            if name=='solo_pr-community-1' and dest=='/app/data' and 'site' in scopes:
                source_db=source/'community.sqlite';copy=root/'community.sqlite'
                with sqlite3.connect('file:'+str(source_db)+'?mode=ro',uri=True) as src,sqlite3.connect(copy) as dst:src.backup(dst)
                with sqlite3.connect(copy) as db:
                    if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise BackupError('sqlite_integrity_failed')
                # Asset directory is separate; never back up the live WAL/database files directly.
                for child in source.iterdir():
                    if child.is_dir() and not child.is_symlink():paths.append(str(child))
    (private/'containers-private.json').write_text(json.dumps(captured))
    for name in ['voronka','solo_pr','signal','lms_end','openolat-solo-pr']:
        source=pathlib.Path('/opt')/name
        for f in source.glob('.env*'):
            if f.is_file() and not f.is_symlink():shutil.copyfile(f,private/(name+'-'+f.name))
        archive=private/(name+'-source.tar')
        with archive.open('wb') as f:
            p=subprocess.run(['git','-C',str(source),'archive','--format=tar','HEAD'],stdout=f,stderr=subprocess.PIPE)
        if p.returncode:raise BackupError('source_archive_failed')
        patch=run(['git','-C',str(source),'diff','HEAD','--binary']).stdout
        (private/(name+'-working.patch')).write_bytes(patch)
    manifest['files']=sorted(set(paths));(root/'manifest.json').write_text(json.dumps(manifest,indent=2))
    return sorted(set(paths)),manifest

def fingerprint(key_line):
    import base64
    parts=key_line.split()
    if len(parts)<3:raise BackupError('invalid_host_key')
    return 'SHA256:'+base64.b64encode(hashlib.sha256(base64.b64decode(parts[2])).digest()).decode().rstrip('=')

def reject_local_destination(addresses):
    interfaces=json.loads(run(['ip','-j','address','show']).stdout)
    local={item['local'].split('%',1)[0] for interface in interfaces for item in interface.get('addr_info',[]) if item.get('local')}
    local.add('213.171.9.30')
    for address in addresses:
        value=address.split('%',1)[0];ip=ipaddress.ip_address(value)
        if value in local or ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast:
            raise BackupError('destination_is_source_server')

def transport(job,temp):
    s=job['settings'];d=s['destination'];c=job['credentials'];temp=pathlib.Path(temp)
    if not c.get('repo_password') or len(c['repo_password'])<20:raise BackupError('repository_key_missing')
    lines=['[solo]']
    if d['kind']=='yandex_disk':
        token={'access_token':c['access_token'],'token_type':'OAuth'}
        if c.get('refresh_token'):token['refresh_token']=c['refresh_token']
        lines+=['type = yandex','app_folder = true','upload_wait = 2s','token = '+json.dumps(token)]
        for key in ['client_id','client_secret']:
            if c.get(key):lines.append(key+' = '+c[key])
    else:
        host=d['host'];addresses={x[4][0] for x in socket.getaddrinfo(host,d['port'],type=socket.SOCK_STREAM)}
        reject_local_destination(addresses)
        key=temp/'identity';key.write_text(c['ssh_private_key']);key.chmod(0o600)
        scan=run(['ssh-keyscan','-T','10','-p',str(d['port']),host]).stdout.decode()
        trusted=[line for line in scan.splitlines() if line and not line.startswith('#') and fingerprint(line)==d['host_key'].rstrip('=')]
        if not trusted:raise BackupError('ssh_host_key_mismatch')
        known=temp/'known_hosts';known.write_text('\n'.join(trusted)+'\n');known.chmod(0o600)
        lines+=['type = sftp','host = '+host,'user = '+d['user'],'port = '+str(d['port']),'key_file = '+str(key),'known_hosts_file = '+str(known)]
    conf=temp/'rclone.conf';conf.write_text('\n'.join(lines)+'\n');conf.chmod(0o600)
    env=os.environ.copy()
    for k in list(env):
        if k.startswith(('RESTIC_','RCLONE_','AWS_')):env.pop(k)
    env.update(RESTIC_PASSWORD=c['repo_password'],RESTIC_REPOSITORY='rclone:solo:'+d['folder'],RCLONE_CONFIG=str(conf),RESTIC_CACHE_DIR=str(STATE/'cache'))
    return env,conf

def restic(args,env,check=True):return run(['restic','--limit-upload','4096',*args],env=env,check=check)

def restore_drill(env,root):
    restored=root/'restore';restored.mkdir(mode=0o700)
    restic(['restore','latest','--tag',instance_tag(),'--target',str(restored),'--include','**/*.dump','--include','**/*.sqlite','--include','**/manifest.json'],env)
    dumps=list(restored.rglob('*.dump'));sqlite=list(restored.rglob('*.sqlite'))
    if not dumps and not sqlite:raise BackupError('restore_has_no_databases')
    container='solo-pr-restore-'+root.name
    image=inspect('lms_end-learning-db-1')['Image']
    run(['docker','run','-d','--rm','--name',container,'--network','none','--memory','1g','--tmpfs','/tmp:rw,mode=1777','-e','PGDATA=/tmp/pgdata','-e','POSTGRES_HOST_AUTH_METHOD=trust',image])
    try:
        for _ in range(45):
            if not run(['docker','exec',container,'pg_isready','-U','postgres'],check=False).returncode:break
            time.sleep(1)
        else:raise BackupError('restore_database_unavailable')
        for i,p in enumerate(dumps):
            db='restore_'+str(i);run(['docker','exec',container,'createdb','-U','postgres','-T','template0',db])
            with p.open('rb') as f:
                cmd=['docker','exec','-i',container,'pg_restore','-U','postgres','-d',db,'--no-owner','--no-acl','--exit-on-error']
                r=subprocess.run(cmd,stdin=f,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            if r.returncode:raise BackupError('database_restore_failed')
        for p in sqlite:
            with sqlite3.connect('file:'+str(p)+'?mode=ro',uri=True) as db:
                if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise BackupError('restore_sqlite_invalid')
    finally:run(['docker','rm','-f',container],check=False)
    return len(dumps)+len(sqlite)

def perform(job):
    root=staging(job);start=time.monotonic();summary={'provider':job['settings']['destination']['kind']}
    try:
        with tempfile.TemporaryDirectory(prefix='credentials-',dir=STATE) as private:
            env,config=transport(job,private)
            if job['run']['kind'] in {'backup','check'}:
                snapshot=restic(['snapshots','--json'],env,check=False)
                if snapshot.returncode:
                    # restic refuses to initialize an existing repository: no overwrite or reset.
                    restic(['init'],env)
            if job['run']['kind']=='backup':
                paths,manifest=capture_sources(job,root)
                args=['backup','--json','--tag','solo-pr','--tag',instance_tag(),'--tag',job['run']['id']]
                if job['settings']['mode']=='full':args+=['--force']
                result=restic([*args,*paths],env)
                records=[json.loads(line) for line in result.stdout.decode().splitlines() if line.startswith('{')]
                end=next((x for x in reversed(records) if x.get('message_type')=='summary'),{})
                summary.update(snapshot_id=end.get('snapshot_id',''),files=end.get('total_files_processed',0),bytes=end.get('total_bytes_processed',0),database_archives=len(manifest['databases']),restore_verified=False)
                if not re.fullmatch(r'[a-f0-9]{8,64}',summary['snapshot_id']):raise BackupError('snapshot_not_confirmed')
                restic(['check','--read-data-subset=2%'],env)
                days=job['settings']['keep_days']
                if days:
                    # The explicit plan can expire old snapshots; always retain two and verify first.
                    restic(['forget','--tag',instance_tag(),'--group-by','','--keep-within',str(days)+'d','--keep-last','2','--prune'],env)
            elif job['run']['kind']=='check':restic(['check','--read-data'],env)
            else:
                summary.update(database_archives=restore_drill(env,root),restore_verified=True)
            # Refreshes performed by rclone are persisted encrypted, never printed.
            if job['settings']['destination']['kind']=='yandex_disk':
                import configparser
                parser=configparser.ConfigParser(interpolation=None);parser.read(config)
                current=json.loads(parser['solo']['token'])
                if current.get('access_token')!=job['credentials'].get('access_token'):
                    bridge({'action':'oauth_refresh','plan_revision':job['run']['plan_revision'],'token':current})
        summary['duration_seconds']=round(time.monotonic()-start)
        return summary
    finally:
        # Only this freshly created root-owned staging directory is removed.
        if root.parent.resolve()==(STATE/'staging').resolve() and root.name==safe_id(job['run']['id']):shutil.rmtree(root)

def instance_tag():
    return 'solo-pr-'+hashlib.sha256(pathlib.Path('/etc/machine-id').read_bytes()).hexdigest()[:16]

def main():
    if os.geteuid()!=0:raise SystemExit('Host backup agent requires root')
    os.umask(0o077);STATE.mkdir(mode=0o700,parents=True,exist_ok=True);STATE.chmod(0o700)
    for binary in ['restic','rclone','docker','ssh-keyscan']:
        if not shutil.which(binary):raise SystemExit('Backup tools not installed')
    with (STATE/'agent.lock').open('w') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        bridge({'action':'reconcile'})
        job=bridge({'action':'claim'})
        if not job:return
        stopped=threading.Event()
        def pulse():
            while not stopped.wait(45):
                try:bridge({'action':'heartbeat'})
                except Exception:pass
        watcher=threading.Thread(target=pulse,daemon=True);watcher.start()
        try:
            try:summary=perform(job);result={'state':'succeeded','summary':summary}
            except BackupError as e:result={'state':'failed','summary':{},'error':str(e) if re.fullmatch('[a-z0-9_]{1,80}',str(e)) else 'backup_failed'}
            except Exception:result={'state':'failed','summary':{},'error':'backup_failed'}
        finally:stopped.set();watcher.join(timeout=20)
        bridge({'action':'finish','id':job['run']['id'],'lease_id':job['lease_id'],**result})
        print(json.dumps({'run':job['run']['id'],'state':result['state']}))
if __name__=='__main__':main()
