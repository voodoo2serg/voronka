#!/usr/bin/env python3
"""Install signed distro restic and a checksum-verified pinned official rclone."""
import hashlib,io,json,os,pathlib,platform,re,shutil,subprocess,urllib.request,urllib.error,zipfile
RCLONE_VERSION='1.76.0'
def main():
    if os.geteuid()!=0 or platform.machine() not in {'x86_64','amd64'}:raise SystemExit('Requires root on amd64 Linux')
    os.umask(0o077);state=pathlib.Path('/var/lib/solo-pr-ops');state.mkdir(mode=0o700,exist_ok=True)
    if not shutil.which('restic'):
        env={**os.environ,'DEBIAN_FRONTEND':'noninteractive'}
        with (state/'backup-tools-install.log').open('a') as log:
            subprocess.run(['apt-get','install','-y','--no-install-recommends','restic'],check=True,env=env,stdout=log,stderr=subprocess.STDOUT)
    name=f'rclone-v{RCLONE_VERSION}-linux-amd64.zip';base=f'https://downloads.rclone.org/v{RCLONE_VERSION}/'
    try:
        with urllib.request.urlopen(base+'SHA256SUMS',timeout=30) as r:checks=r.read().decode()
        match=re.search(r'(?m)^([a-fA-F0-9]{64})\s+\*?'+re.escape(name)+r'\s*$',checks)
        if not match:raise RuntimeError('Official checksum not found')
        expected=match.group(1).lower()
        with urllib.request.urlopen(base+name,timeout=90) as r:data=r.read(60*1024*1024)
    except urllib.error.HTTPError as error:
        if error.code!=403:raise
        # Official GitHub release API is an alternate vendor distribution channel.
        headers={'User-Agent':'SoloPR-backup-installer','Accept':'application/vnd.github+json'}
        req=urllib.request.Request(f'https://api.github.com/repos/rclone/rclone/releases/tags/v{RCLONE_VERSION}',headers=headers)
        with urllib.request.urlopen(req,timeout=30) as r:release=json.load(r)
        asset=next(a for a in release['assets'] if a['name']==name)
        digest=asset.get('digest') or ''
        if not re.fullmatch(r'sha256:[a-f0-9]{64}',digest):raise RuntimeError('Release digest not available')
        expected=digest.split(':',1)[1]
        req=urllib.request.Request(asset['url'],headers={**headers,'Accept':'application/octet-stream'})
        with urllib.request.urlopen(req,timeout=90) as r:data=r.read(60*1024*1024)
    if hashlib.sha256(data).hexdigest()!=expected:raise RuntimeError('Official release checksum mismatch')
    with zipfile.ZipFile(io.BytesIO(data)) as z:binary=z.read(f'rclone-v{RCLONE_VERSION}-linux-amd64/rclone')
    target=pathlib.Path('/usr/local/bin/rclone');candidate=target.with_suffix('.candidate')
    candidate.write_bytes(binary);candidate.chmod(0o755)
    help_text=subprocess.run([str(candidate),'help','backend','yandex'],capture_output=True,text=True,check=True).stdout
    if '--yandex-app-folder' not in help_text:raise RuntimeError('Application-folder-only access not supported')
    candidate.replace(target)
    result={'rclone_version':RCLONE_VERSION,'official_archive_sha256':expected,'rclone_binary_sha256':hashlib.sha256(binary).hexdigest(),'restic':subprocess.run(['restic','version'],capture_output=True,text=True,check=True).stdout.strip(),'yandex_application_folder_supported':True}
    (state/'backup-tools.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
if __name__=='__main__':main()
