"""Host changes must stay narrow and reject shell syntax before execution."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest

path=Path(__file__).parents[1]/'scripts/ops/harden_host.py'
spec=importlib.util.spec_from_file_location('host_hardening',path)
host=importlib.util.module_from_spec(spec);spec.loader.exec_module(host)

def test_firewall_never_flushes_other_chains_or_injects(monkeypatch):
    calls=[]
    monkeypatch.setattr(host,'command',lambda args,**kw:calls.append((args,kw)) or SimpleNamespace(returncode=0))
    host.replace_owned_chain('iptables','SOLOPR_HOST',[['-p','tcp','--dport','8000','-j','DROP']])
    assert len(calls)==2
    payload=calls[1][1]['input'];assert '-F SOLOPR_HOST' in payload
    assert '-F INPUT' not in payload and '-F FORWARD' not in payload and '--noflush' in calls[1][0]
    with pytest.raises(ValueError):host.replace_owned_chain('iptables','INPUT',[['-j','DROP']])
    with pytest.raises(ValueError):host.replace_owned_chain('iptables','SOLOPR_HOST',[['-s','1.2.3.4; id','-j','ACCEPT']])
    assert len(calls)==2

def test_public_key_only_accepts_public_key_format():
    assert host.validate_public_key('ssh-ed25519 QUJDRA== operator')==['ssh-ed25519','QUJDRA==']
    for value in ['-----BEGIN OPENSSH PRIVATE KEY-----','ssh-ed25519 abc;whoami','command=anything ssh-ed25519 abc']:
        with pytest.raises(ValueError):host.validate_public_key(value)
