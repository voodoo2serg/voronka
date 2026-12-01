"""An alternate name or interface of the source server is not an offsite copy."""
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import pytest

pytestmark=pytest.mark.skipif(os.name!='posix',reason='The host agent runs on Linux')

@pytest.mark.parametrize('address',['127.0.0.2','::1','169.254.1.2','224.0.0.1','0.0.0.0','10.20.30.40','213.171.9.30'])
def test_sftp_alias_or_local_interface_is_not_offsite(monkeypatch,address):
    agent=load_agent(monkeypatch)
    with pytest.raises(agent.BackupError,match='destination_is_source_server'):
        agent.reject_local_destination({address})

def test_remote_address_can_reach_the_separate_host_key_check(monkeypatch):
    agent=load_agent(monkeypatch)
    agent.reject_local_destination({'198.51.100.10'})

def load_agent(monkeypatch):
    path=Path(__file__).parents[1]/'scripts/ops/backup_agent.py'
    spec=importlib.util.spec_from_file_location('backup_destination_host_agent',path)
    agent=importlib.util.module_from_spec(spec);spec.loader.exec_module(agent)
    def interfaces(args):
        assert args==['ip','-j','address','show']
        return SimpleNamespace(stdout=json.dumps([{'addr_info':[{'local':'10.20.30.40'}]}]).encode())
    monkeypatch.setattr(agent,'run',interfaces)
    return agent
