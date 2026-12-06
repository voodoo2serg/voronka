"""Read-only central policy. Native ACLs remain an additional restriction.

No stale positive cache: a failed lookup in enforce mode denies the request.
Only call with an issuer/subject from the server's verified identity binding.
"""
import hashlib
import hmac
import json
import logging
import os
import time
import uuid
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from fastapi import HTTPException


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_policy(req):
    return build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=3)


def mode():
    value = os.getenv('PLATFORM_ACCESS_MODE', 'off')
    if value not in {'off', 'shadow', 'enforce'}:
        raise HTTPException(503, 'Проверка прав не настроена')
    return value


def read_policy(issuer, subject, service, *, project=None, action=None, allow_denied=False):
    selected = mode()
    if selected == 'off':
        return None
    try:
        url = os.getenv('PLATFORM_POLICY_URL', '')
        parsed = urlsplit(url)
        secret = os.getenv('PLATFORM_POLICY_READ_SECRET', '')
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or
                parsed.password or parsed.query or parsed.fragment or len(secret) < 32 or
                not issuer or not subject):
            raise ValueError('configuration_or_identity')
        body = {'issuer': issuer, 'subject': subject, 'service': service}
        if project is not None:
            body['project'] = project
        if action is not None:
            body['action'] = action
        raw = json.dumps(body, separators=(',', ':')).encode()
        stamp, nonce = str(int(time.time())), str(uuid.uuid4())
        signature = hmac.new(secret.encode(), b'platform-policy-v1\n'+stamp.encode()+b'\n'+nonce.encode()+b'\n'+raw, hashlib.sha256).hexdigest()
        req = Request(url, data=raw, headers={'content-type': 'application/json', 'x-platform-timestamp': stamp, 'x-platform-nonce': nonce, 'x-platform-signature': signature})
        with open_policy(req) as response:
            if response.status != 200:
                raise ValueError('policy_response')
            data = response.read(16385)
        if len(data) > 16384:
            raise ValueError('policy_size')
        value = json.loads(data)
        if (not isinstance(value, dict) or type(value.get('allowed')) is not bool or
                value.get('role') not in {'superadmin', 'admin', 'system_user', 'external_user'} or
                type(value.get('revision')) is not int or value['revision'] < 0 or
                type(value.get('expiresAt')) not in {int, float} or
                not time.time()*1000 < value['expiresAt'] <= time.time()*1000+31000 or
                (value.get('projects') is not None and (not isinstance(value['projects'], list) or any(not isinstance(p, str) for p in value['projects'])))):
            raise ValueError('policy_contract')
        if selected == 'shadow':
            logging.getLogger(__name__).info('platform_policy_shadow allowed=%s service=%s', value['allowed'], service)
            return None
        if not value['allowed'] and not allow_denied:
            raise HTTPException(403, 'Доступ к сервису отключён')
        return value
    except HTTPException:
        raise
    except Exception:
        if selected == 'shadow':
            logging.getLogger(__name__).warning('platform_policy_shadow_unavailable service=%s', service)
            return None
        raise HTTPException(503, 'Не удалось проверить доступ. Повторите позже.') from None
