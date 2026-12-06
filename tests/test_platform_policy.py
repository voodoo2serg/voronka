import hashlib
import hmac
import io
import json
import os
import time
from contextlib import contextmanager
from unittest.mock import patch
import pytest
from fastapi import HTTPException
from app import platform_policy as policy


@contextmanager
def configured(selected='enforce'):
    with patch.dict(os.environ, {'PLATFORM_ACCESS_MODE': selected, 'PLATFORM_POLICY_URL': 'https://cms.example.invalid/api/internal/access-policy', 'PLATFORM_POLICY_READ_SECRET': 'fixture-platform-read-secret-32-characters'}):
        yield


class Response(io.BytesIO):
    status = 200


def result(**extra):
    return {'allowed': True, 'role': 'admin', 'projects': None, 'revision': 7, 'expiresAt': time.time()*1000+30000, **extra}


def test_off_never_calls_network():
    with configured('off'), patch.object(policy, 'open_policy', side_effect=AssertionError('network')):
        assert policy.read_policy('', '', 'crm') is None


def test_signature_and_bound_identity():
    def send(request):
        headers = dict((k.lower(), v) for k, v in request.header_items())
        expected = hmac.new(os.environ['PLATFORM_POLICY_READ_SECRET'].encode(), b'platform-policy-v1\n'+headers['x-platform-timestamp'].encode()+b'\n'+headers['x-platform-nonce'].encode()+b'\n'+request.data, hashlib.sha256).hexdigest()
        assert headers['x-platform-signature'] == expected
        assert json.loads(request.data) == {'issuer': 'issuer', 'subject': 'sub', 'service': 'crm', 'project': 'p1'}
        return Response(json.dumps(result(projects=['p1'])).encode())
    with configured(), patch.object(policy, 'open_policy', side_effect=send):
        assert policy.read_policy('issuer', 'sub', 'crm', project='p1')['revision'] == 7


@pytest.mark.parametrize('body', [result(allowed=False), result(expiresAt=0), result(role='owner'), result(projects='all'), result(allowed='true')])
def test_denial_or_invalid_response_is_closed(body):
    with configured(), patch.object(policy, 'open_policy', return_value=Response(json.dumps(body).encode())):
        with pytest.raises(HTTPException) as error:
            policy.read_policy('issuer', 'sub', 'crm')
        assert error.value.status_code in {403, 503}


def test_unavailable_policy_never_reuses_previous_allow():
    with configured(), patch.object(policy, 'open_policy', side_effect=[Response(json.dumps(result()).encode()), OSError('fixture')]):
        assert policy.read_policy('issuer', 'sub', 'crm')['allowed']
        with pytest.raises(HTTPException) as error:
            policy.read_policy('issuer', 'sub', 'crm')
        assert error.value.status_code == 503


def test_shadow_does_not_change_native_decision():
    with configured('shadow'), patch.object(policy, 'open_policy', side_effect=OSError('fixture')):
        assert policy.read_policy('issuer', 'sub', 'crm') is None


def test_redirect_is_not_followed():
    assert policy.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://other.invalid') is None
