#!/usr/bin/env python3
"""Auditable, narrow host changes. SSH changes require an existing key login.

Never changes application data or flushes the system firewall. A rollback timer
protects SSH changes; it is cancelled only through a new, verified key session.
"""
from __future__ import annotations
import argparse
import datetime as dt
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

STATE = Path("/var/lib/solo-pr-ops")
SSH_DROPIN = Path("/etc/ssh/sshd_config.d/00-solo-pr-hardening.conf")
BLOCKED_PORTS = (8000, 3005, 8091)
MONITOR_PORT = 10050

def command(args, *, check=True, **kwargs):
    return subprocess.run(args, check=check, capture_output=True, text=True, **kwargs)

def root_only():
    if os.geteuid() != 0:
        raise RuntimeError("This operation requires root")
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    STATE.chmod(0o700)

def validate_public_key(value):
    parts=value.strip().split()
    if len(parts)<2 or parts[0] not in {"ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256"} or not re.fullmatch(r"[A-Za-z0-9+/=]+",parts[1]):
        raise ValueError("Invalid public key")
    return parts[:2]

def apply_ssh():
    if not os.environ.get('SSH_CONNECTION'):
        raise RuntimeError('Use a fresh SSH session authenticated with the existing key')
    previous=SSH_DROPIN.read_bytes() if SSH_DROPIN.exists() else None
    backup=STATE/"ssh-dropin.previous"
    if previous is not None:backup.write_bytes(previous)
    rollback=STATE/"ssh-rollback.py"
    rollback.write_text("from pathlib import Path\nimport subprocess\np=Path("+repr(str(SSH_DROPIN))+")\nb=Path("+repr(str(backup))+")\n"+("p.write_bytes(b.read_bytes())\n" if previous is not None else "p.unlink(missing_ok=True)\n")+"subprocess.run(['/usr/sbin/sshd','-t'],check=True)\nsubprocess.run(['systemctl','reload','ssh'],check=True)\n")
    command(["systemd-run","--unit=solo-pr-ssh-rollback","--on-active=5m","/usr/bin/python3",str(rollback)])
    try:
        SSH_DROPIN.write_text("# Existing administrator passwords remain valid; root accepts keys only.\nPermitRootLogin prohibit-password\nPubkeyAuthentication yes\n")
        SSH_DROPIN.chmod(0o600)
        command(["/usr/sbin/sshd","-t"])
        effective=dict(line.split(None,1) for line in command(["/usr/sbin/sshd","-T"]).stdout.splitlines())
        assert effective['permitrootlogin'] in {'prohibit-password','without-password'} and effective['pubkeyauthentication']=='yes'
        command(["systemctl","reload","ssh"])
    except BaseException:
        command(["/usr/bin/python3",str(rollback)],check=False)
        raise
    return {"root_login":"key_only","other_admin_password_policy_changed":False,"rollback_minutes":5,"requires_fresh_key_login_before_confirm":True}

def confirm_ssh():
    if not os.environ.get('SSH_CONNECTION'):raise RuntimeError('Verify a new SSH key session first')
    command(["systemctl","stop","solo-pr-ssh-rollback.timer"])
    return {"ssh_hardening_confirmed":True,"rollback_cancelled":True}

def secure_backups():
    changed=0
    for base in [Path('/opt/backups'),Path('/opt/voronka/backups')]:
        if not base.exists():continue
        if base.resolve()!=base or base.is_symlink():raise RuntimeError("Unexpected backup directory")
        base.chmod(0o700)
        for parent,dirs,files in os.walk(base,followlinks=False):
            for name in dirs+files:
                p=Path(parent)/name
                if p.is_symlink():continue
                mode=p.stat().st_mode
                new=0o700 if p.is_dir() or mode&0o100 else 0o600
                if mode&0o777!=new:p.chmod(new);changed+=1
    return {"paths_secured":['/opt/backups','/opt/voronka/backups'],"entries_changed":changed}

def monitoring_sources():
    values=[]
    for p in [Path('/etc/zabbix/zabbix_agentd.conf'),Path('/etc/zabbix/zabbix_agent2.conf')]:
        if p.is_file():
            for line in p.read_text().splitlines():
                if line.startswith('Server='):
                    for item in line.split('=',1)[1].split(','):
                        network=ipaddress.ip_network(item.strip(),strict=False)
                        if network.prefixlen==0:raise RuntimeError('Monitoring must have explicit source networks')
                        values.append(str(network))
    return sorted(set(values))

def ensure_rule(binary,chain,rule):
    if command([binary,'-C',chain,*rule],check=False).returncode:
        command([binary,'-A',chain,*rule])

def replace_owned_chain(binary,chain,rules):
    if chain not in {'SOLOPR_HOST','SOLOPR_DOCKER'}:raise ValueError('Not a managed chain')
    # --noflush retains every other chain; only our own chain is rebuilt atomically.
    for rule in rules:
        if any(not re.fullmatch(r'[A-Za-z0-9_.,:/=-]+',str(v)) for v in rule):raise ValueError('Invalid firewall argument')
    text='*filter\n:'+chain+' - [0:0]\n-F '+chain+'\n'+''.join('-A '+chain+' '+' '.join(rule)+'\n' for rule in rules)+'COMMIT\n'
    restore='ip6tables-restore' if binary=='ip6tables' else 'iptables-restore'
    command([restore,'--noflush','--test'],input=text)
    command([restore,'--noflush'],input=text)

def firewall():
    routes=json.loads(command(['ip','-j','route','get','1.1.1.1']).stdout)
    iface=routes[0]['dev']
    if not re.fullmatch(r'[A-Za-z0-9_.:-]+',iface):raise RuntimeError('Invalid interface')
    allow=monitoring_sources()
    for binary,version in [('iptables',4),('ip6tables',6)]:
        if not shutil.which(binary):continue
        host=[['-m','conntrack','--ctstate','ESTABLISHED,RELATED','-j','RETURN']]
        for cidr in allow:
            if ipaddress.ip_network(cidr).version==version:host.append(['-p','tcp','-s',cidr,'--dport',str(MONITOR_PORT),'-j','RETURN'])
        host += [['-p','tcp','-m','multiport','--dports',','.join(map(str,[*BLOCKED_PORTS,MONITOR_PORT])),'-j','DROP'],['-j','RETURN']]
        replace_owned_chain(binary,'SOLOPR_HOST',host)
        jump=['-i',iface,'-j','SOLOPR_HOST']
        if command([binary,'-C','INPUT',*jump],check=False).returncode:command([binary,'-I','INPUT','1',*jump])
        if not command([binary,'-S','DOCKER-USER'],check=False).returncode:
            forward=[['-m','conntrack','--ctstate','ESTABLISHED,RELATED','-j','RETURN']]
            for port in BLOCKED_PORTS:
                forward.append(['-p','tcp','-m','conntrack','--ctorigdstport',str(port),'-j','DROP'])
            forward.append(['-j','RETURN']);replace_owned_chain(binary,'SOLOPR_DOCKER',forward)
            jump=['-i',iface,'-j','SOLOPR_DOCKER']
            if command([binary,'-C','DOCKER-USER',*jump],check=False).returncode:command([binary,'-I','DOCKER-USER','1',*jump])
    return {'blocked_direct_ports':list(BLOCKED_PORTS),'monitoring_sources_preserved':allow,'interface':iface,'ssh_and_mail_unchanged':True}

def restart_policy():
    names=command(['docker','ps','--format','{{.Names}}']).stdout.splitlines()
    targets=[n for n in names if n.startswith('signal-')]
    for name in targets:command(['docker','update','--restart','unless-stopped',name])
    return {'restart_policy':'unless-stopped','containers':targets,'containers_restarted':False}

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['apply-ssh','confirm-ssh','secure-backups','firewall','restart-policy']);a=p.parse_args();root_only()
    functions={'apply-ssh':apply_ssh,'confirm-ssh':confirm_ssh,'secure-backups':secure_backups,'firewall':firewall,'restart-policy':restart_policy}
    result=functions[a.action]();(STATE/(a.action+'.json')).write_text(json.dumps(result,indent=2));print(json.dumps(result))
if __name__=='__main__':main()
