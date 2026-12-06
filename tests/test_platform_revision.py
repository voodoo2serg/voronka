from contextlib import contextmanager
import os
from unittest.mock import patch
import pytest
from fastapi import HTTPException
from app import platform_revision as guard


class Cache:
    def __init__(self):self.values={}
    def set(self,key,value,nx,ex):
        if key in self.values:return False
        self.values[key]=value
        return True
    def eval(self,script,count,key,token):
        if self.values.get(key)==token:del self.values[key]


@contextmanager
def fixture(revision=3):
    cache=Cache()
    with patch.dict(os.environ,{'PLATFORM_ACCESS_MODE':'enforce','REDIS_URL':'redis://fixture.invalid'}),patch.object(guard.redis.Redis,'from_url',return_value=cache),patch.object(guard,'read_policy',return_value={'revision':revision}) as lookup:
        yield cache,lookup


def command(revision=3):return {'assignmentRevision':revision,'target':{'issuer':'issuer','subject':'subject'}}


def test_stale_native_command_never_enters_write():
    with fixture(4):
        with pytest.raises(HTTPException) as error:
            with guard.revision_guard(command(3),'crm'):
                pytest.fail('stale write')
        assert error.value.status_code==409


def test_serializes_subject_and_releases_only_own_lease():
    with fixture() as (cache,lookup):
        with guard.revision_guard(command(),'crm'):
            assert cache.values
            with pytest.raises(HTTPException) as error:
                with guard.revision_guard(command(),'crm'):pytest.fail('concurrent write')
            assert error.value.status_code==409
            with guard.revision_guard(command(),'signal'):pass
        assert not cache.values
        lookup.assert_any_call('issuer','subject','crm',allow_denied=True)
        with guard.revision_guard(command(),'crm'):pass


def test_expired_lease_is_not_released_for_another_worker():
    with fixture() as (cache,_):
        with guard.revision_guard(command(),'crm'):
            key=next(iter(cache.values));cache.values[key]='another-worker'
        assert cache.values[key]=='another-worker'


def test_legacy_command_does_not_require_new_policy():
    with patch.object(guard,'read_policy',side_effect=AssertionError('network')):
        with guard.revision_guard({},'crm'):pass


@pytest.mark.parametrize('revision',[True,0,'3'])
def test_invalid_revision_is_rejected(revision):
    with fixture():
        with pytest.raises(HTTPException):
            with guard.revision_guard(command(revision),'crm'):pytest.fail('invalid write')
