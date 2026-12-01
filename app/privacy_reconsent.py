"""Explicit, request-bound service admission. Never remove an address tombstone.

A trusted issuer attests a NEW email-link proof and NEW consent after a CRM
challenge. Only the owner can approve it. No delivery or identity resurrection.
"""
import hashlib
import hmac
import json
import os
import secrets
import base64
from urllib.parse import urlsplit
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError
from sqlalchemy import select, update

from app.crm_models import (
    Consent, ContactPoint, ContactVerification, IntegrationInbox, OidcLink, PersonLink,
)
from app.crm_service import audit, create_profile, normalize_email, uid
from app.db import Project, now
from app.privacy_guard import lock, request_tokens, tokens

VERSION = 'crm-reconsent/1'
CHALLENGES = 'privacy_reconsent_challenge'
RECEIPTS = 'privacy_reconsent_receipt'
REVIEWS = 'privacy_reconsent_review'
LIFETIME = 900
Hash = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class ChallengeRequest(Strict):
    project_id: str = Field(min_length=1, max_length=36)
    email: str = Field(min_length=3, max_length=250)
    request_key: str = Field(min_length=36, max_length=36)


class ApprovalRequest(Strict):
    receipt_json: str = Field(min_length=2, max_length=16000)
    signature: Hash


class Receipt(Strict):
    version: Literal['crm-reconsent/1']
    issuer: str = Field(min_length=1, max_length=250)
    receipt_id: str = Field(min_length=36, max_length=36)
    challenge_id: str = Field(min_length=36, max_length=36)
    challenge_nonce: str = Field(min_length=32, max_length=100)
    new_request_id: str = Field(min_length=36, max_length=36)
    new_subject: str = Field(min_length=36, max_length=36)
    project_id: str = Field(min_length=1, max_length=36)
    email_hash: Hash
    revocation_generation: Hash
    purpose: Literal['service']
    verification_method: Literal['email_link']
    processing_consent: StrictBool
    service_consent: StrictBool
    marketing_consent: StrictBool
    consent_version: str = Field(min_length=1, max_length=80)
    consent_text: str = Field(min_length=20, max_length=4000)
    consent_text_hash: Hash
    consented_at: StrictInt
    verified_at: StrictInt
    issued_at: StrictInt
    expires_at: StrictInt


def sha(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def configuration():
    # No generic inbound, webhook, OIDC or provisioning credential fallback.
    secret = os.getenv('CRM_RECONSENT_RECEIPT_SECRET', '')
    issuer = os.getenv('CRM_RECONSENT_RECEIPT_ISSUER', '')
    if len(secret.encode('utf-8')) < 32 or not issuer or issuer != issuer.strip():
        raise HTTPException(503, 'Подтверждение нового обращения не настроено')
    return secret, issuer


def uuid_value(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, 'Неверный номер подтверждения') from None


def generation(db, keys):
    rows = []
    pending = False
    for row in db.scalars(select(IntegrationInbox).where(IntegrationInbox.kind == 'subject.delete')):
        if set(keys).intersection(request_tokens(row)):
            rows.append([row.id, row.state])
            pending = pending or row.state == 'pending_review'
    # States are immutable after a decision. A new request changes this digest
    # even if it is later retained: an old receipt cannot silently revive.
    return sha(json.dumps(sorted(rows), separators=(',', ':'))), pending


def context(db, deletion_id, email, new_subject):
    deletion = db.get(IntegrationInbox, deletion_id)
    if not deletion or deletion.kind != 'subject.delete':
        raise HTTPException(404, 'Запрос удаления не найден')
    if deletion.state != 'revoked':
        raise HTTPException(409, 'Сначала необходимо решение об отзыве')
    address_keys = tokens(email=email)
    if not set(address_keys).intersection(request_tokens(deletion)):
        raise HTTPException(409, 'Адрес не соответствует запросу удаления')
    keys = sorted(set(request_tokens(deletion) + tokens(email=email, subject=new_subject)))
    lock(db, keys)
    db.refresh(deletion)
    if deletion.state != 'revoked':
        raise HTTPException(409, 'Решение по запросу изменилось')
    version, pending = generation(db, keys)
    if pending:
        raise HTTPException(409, 'Новый запрос удаления ещё рассматривается')
    return version


def public_challenge(row):
    value = row.payload
    return {key: value[key] for key in (
        'version', 'deletion_request_id', 'project_id', 'challenge_nonce',
        'new_request_id', 'new_subject', 'email_hash', 'revocation_generation',
        'issued_at', 'expires_at',
    )} | {'challenge_id': row.id}


def challenge(db, deletion_id, body, actor):
    configuration()
    uuid_value(body.request_key)
    try:
        email = normalize_email(body.email)
        if not email:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, 'Проверьте адрес электронной почты') from None
    if not db.get(Project, body.project_id):
        raise HTTPException(404, 'Проект не найден')
    prior = db.scalar(select(IntegrationInbox).where(
        IntegrationInbox.source == CHALLENGES, IntegrationInbox.event_key == body.request_key))
    new_subject = prior.payload['new_subject'] if prior else uid()
    version = context(db, deletion_id, email, new_subject)
    # Read again under the shared address/subject advisory locks.
    prior = db.scalar(select(IntegrationInbox).where(
        IntegrationInbox.source == CHALLENGES, IntegrationInbox.event_key == body.request_key))
    at = int(now().timestamp())
    if prior:
        data = prior.payload
        if (data['deletion_request_id'], data['email'], data['project_id']) != (deletion_id, email, body.project_id):
            raise HTTPException(409, 'Ключ уже использован для другого обращения')
        if data['revocation_generation'] != version or data['expires_at'] <= at:
            raise HTTPException(409, 'Создайте новое подтверждение обращения')
        return public_challenge(prior)
    value = {
        'version': VERSION, 'deletion_request_id': deletion_id, 'project_id': body.project_id,
        'email': email, 'email_hash': sha(email), 'new_request_id': uid(), 'new_subject': new_subject,
        'challenge_nonce': secrets.token_urlsafe(32), 'revocation_generation': version,
        'issued_at': at, 'expires_at': at + LIFETIME,
    }
    row = IntegrationInbox(id=uid(), source=CHALLENGES, event_key=body.request_key,
                           kind='privacy.reconsent_challenge', payload=value, state='pending')
    db.add(row)
    db.flush()
    audit(db, actor, 'privacy.reconsent_challenge', challenge_id=row.id, request_id=value['new_request_id'])
    return public_challenge(row)


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate key')
        result[key] = value
    return result


def verified_receipt(body):
    secret, issuer = configuration()
    try:
        raw = body.receipt_json.encode('utf-8')
    except UnicodeEncodeError:
        raise HTTPException(422, 'Неверное подтверждение нового обращения') from None
    if len(raw) > 16000:
        raise HTTPException(413, 'Подтверждение слишком большое')
    expected = hmac.new(secret.encode('utf-8'), VERSION.encode() + b'\n' + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, body.signature):
        raise HTTPException(401, 'Подпись подтверждения не принята')
    try:
        receipt = Receipt.model_validate(json.loads(raw, object_pairs_hook=reject_duplicate_keys))
    except (ValueError, ValidationError, TypeError):
        raise HTTPException(422, 'Неверное подтверждение нового обращения') from None
    if receipt.issuer != issuer:
        raise HTTPException(403, 'Источник подтверждения не разрешён')
    for value in (receipt.receipt_id, receipt.challenge_id, receipt.new_request_id, receipt.new_subject):
        uuid_value(value)
    if not receipt.processing_consent or not receipt.service_consent or receipt.marketing_consent:
        raise HTTPException(422, 'Нужно новое согласие на обслуживание; рассылки не разрешаются')
    if sha(receipt.consent_text) != receipt.consent_text_hash:
        raise HTTPException(422, 'Текст согласия не совпадает с подтверждением')
    return receipt, sha(body.receipt_json)


def checked(db, deletion_id, body):
    receipt, body_hash = verified_receipt(body)
    row = db.get(IntegrationInbox, receipt.challenge_id)
    if not row or row.source != CHALLENGES:
        raise HTTPException(404, 'Подтверждение обращения не найдено')
    data = row.payload
    if data['deletion_request_id'] != deletion_id:
        raise HTTPException(409, 'Подтверждение относится к другому запросу')
    version = context(db, deletion_id, data['email'], data['new_subject'])
    row = db.scalar(select(IntegrationInbox).where(IntegrationInbox.id == row.id).with_for_update())
    data = row.payload
    for key in ('challenge_nonce', 'new_request_id', 'new_subject', 'project_id', 'email_hash', 'revocation_generation'):
        if getattr(receipt, key) != data[key]:
            raise HTTPException(409, 'Подтверждение относится к другому обращению')
    if version != receipt.revocation_generation:
        raise HTTPException(409, 'Появилось новое решение по персональным данным')
    if not db.get(Project,receipt.project_id):
        raise HTTPException(404,'Проект не найден')
    at = int(now().timestamp())
    if not (data['issued_at'] <= receipt.verified_at <= receipt.issued_at <= at
            and data['issued_at'] <= receipt.consented_at <= receipt.issued_at
            and receipt.issued_at < receipt.expires_at <= data['expires_at']
            and receipt.expires_at - receipt.issued_at <= LIFETIME
            and at < receipt.expires_at):
        raise HTTPException(409, 'Нужно новое подтверждение адреса и согласия после запроса')
    return receipt,body_hash,row,version


def approve(db, deletion_id, body, actor):
    receipt,body_hash,row,version=checked(db,deletion_id,body)
    data=row.payload
    prior = db.scalar(select(IntegrationInbox).where(
        IntegrationInbox.source == RECEIPTS, IntegrationInbox.event_key == receipt.receipt_id))
    if prior:
        if prior.payload['body_hash'] != body_hash or prior.payload['challenge_id'] != row.id:
            raise HTTPException(409, 'Подтверждение уже использовано иначе')
        return {**prior.payload['result'], 'duplicate': True}
    if row.state not in {'pending','receipt_pending'}:
        raise HTTPException(409, 'Подтверждение уже использовано')
    if row.state=='receipt_pending' and data.get('staged_receipt_id')!=receipt.receipt_id:
        raise HTTPException(409,'Другое подтверждение уже ожидает решения')
    subject_keys=tokens(subject=receipt.new_subject)
    if any(db.scalar(select(IntegrationInbox.id).where(IntegrationInbox.source=='privacy_tombstone',
            IntegrationInbox.event_key==key)) for key in subject_keys):
        raise HTTPException(409,'Отозванную личность восстанавливать нельзя')
    if db.scalar(select(OidcLink.id).where(OidcLink.subject == receipt.new_subject)) or db.scalar(
            select(PersonLink.id).where(PersonLink.native_id == receipt.new_subject)):
        raise HTTPException(409, 'Личность уже связана; старую привязку восстанавливать нельзя')
    # Compare-and-set also protects databases without SELECT FOR UPDATE.
    claimed = db.execute(update(IntegrationInbox).where(
        IntegrationInbox.id == row.id, IntegrationInbox.state == row.state).values(state='approved'))
    if claimed.rowcount != 1:
        raise HTTPException(409, 'Подтверждение уже используется')
    # Always create a NEW contact/person. Never select an old profile by email.
    profile = create_profile(db, receipt.project_id, {
        'email': data['email'], 'source': 'privacy_reconsent',
        'extra': {'email_verified': True, 'email_allowed': False, 'processing_consent': True,
                  'marketing_consent': False, 'privacy_reconsent': {
                      'receipt_id': receipt.receipt_id, 'new_request_id': receipt.new_request_id,
                      'new_subject': receipt.new_subject, 'revocation_generation': version}},
    })
    point = db.scalar(select(ContactPoint).where(
        ContactPoint.person_id == profile.person_id, ContactPoint.channel == 'email'))
    point.verified = True
    evidence = json.dumps({'receipt_id': receipt.receipt_id, 'challenge_id': row.id,
                           'consent_text_hash': receipt.consent_text_hash}, separators=(',', ':'))
    db.add(ContactVerification(id=uid(), contact_point_id=point.id, method='reconsent_email_link',
        outcome='verified', actor_id=actor.telegram_id,
        verified_at=datetime.fromtimestamp(receipt.verified_at, timezone.utc), evidence=evidence))
    for purpose in ('service', 'marketing', 'transactional', 'analytics'):
        db.add(Consent(id=uid(), contact_point_id=point.id, purpose=purpose,
            status='granted' if purpose == 'service' else 'denied', evidence=evidence,
            revoked_at=None if purpose == 'service' else now()))
    db.add(PersonLink(id=uid(), person_id=profile.person_id, service='crm_reconsent',
                      native_id=receipt.new_subject, verified_by='signed_reconsent'))
    result = {'new_request_id': receipt.new_request_id, 'new_subject': receipt.new_subject,
              'project_id': receipt.project_id, 'person_id': profile.person_id,
              'profile_id': profile.id, 'contact_point_id': point.id, 'marketing': False,
              'messages_queued': 0}
    db.add(IntegrationInbox(id=uid(), source=RECEIPTS, event_key=receipt.receipt_id,
        kind='privacy.reconsent_approved', state='applied', profile_id=profile.id,
        payload={'challenge_id': row.id, 'body_hash': body_hash, 'receipt': receipt.model_dump(),
                 'receipt_json':body.receipt_json,'signature':body.signature,
                 'result': result, 'approved_by': actor.telegram_id, 'approved_at': now().isoformat()}))
    audit(db, actor, 'privacy.reconsent_approved', receipt_id=receipt.receipt_id,
          request_id=receipt.new_request_id, profile_id=profile.id)
    db.flush()
    return {**result, 'duplicate': False}


def invite_token(row,secret):
    value=VERSION+'\n'+row.id+'\n'+row.payload['challenge_nonce']+'\n'+row.payload['revocation_generation']
    return base64.urlsafe_b64encode(hmac.new(secret.encode(),b'crm-reconsent-invite/1\n'+value.encode(),hashlib.sha256).digest()).decode().rstrip('=')


def invite(db,deletion_id,body,actor):
    secret,_=configuration()
    url=os.getenv('CRM_RECONSENT_SITE_URL','').strip()
    parsed=urlsplit(url)
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise HTTPException(503,'Страница подтверждения не подключена')
    value=challenge(db,deletion_id,body,actor)
    row=db.get(IntegrationInbox,value['challenge_id'])
    if row.state!='pending':raise HTTPException(409,'Создайте новое приглашение')
    token=invite_token(row,secret)
    row.payload={**row.payload,'invite_hash':sha(token)}
    return {**value,'invite_url':url.rstrip('/')+'/#invite='+token}


def resolve(db,raw,headers):
    secret,issuer=configuration()
    ts=headers.get('x-reconsent-timestamp','')
    if not ts.isdigit() or len(ts)!=10 or abs(int(now().timestamp())-int(ts))>300 or headers.get('x-reconsent-issuer')!=issuer:
        raise HTTPException(401,'Источник приглашения не подтверждён')
    expected=hmac.new(secret.encode(),b'crm-reconsent-resolve/1\n'+ts.encode()+b'\n'+raw,hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,headers.get('x-reconsent-signature','')):
        raise HTTPException(401,'Подпись приглашения не принята')
    try:
        body=json.loads(raw,object_pairs_hook=reject_duplicate_keys)
        if set(body)!={'token'} or not isinstance(body['token'],str) or len(body['token'])!=43:raise ValueError()
    except (ValueError,TypeError):raise HTTPException(422,'Неверное приглашение') from None
    row=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source==CHALLENGES,
        IntegrationInbox.payload['invite_hash'].as_string()==sha(body['token'])))
    if not row or not hmac.compare_digest(invite_token(row,secret),body['token']):
        raise HTTPException(410,'Приглашение недоступно')
    p=row.payload
    if row.state!='pending' or p['expires_at']<=int(now().timestamp()):raise HTTPException(410,'Приглашение уже использовано или истекло')
    if context(db,p['deletion_request_id'],p['email'],p['new_subject'])!=p['revocation_generation']:
        raise HTTPException(409,'Нужно новое приглашение')
    return {**public_challenge(row),'email':p['email']}


def stage(db,body):
    receipt,_=verified_receipt(body)
    challenge_row=db.get(IntegrationInbox,receipt.challenge_id)
    if not challenge_row or challenge_row.source!=CHALLENGES or not challenge_row.payload.get('invite_hash'):
        raise HTTPException(404,'Приглашение не найдено')
    deletion_id=challenge_row.payload['deletion_request_id']
    receipt,body_hash,row,_=checked(db,deletion_id,body)
    prior=db.scalar(select(IntegrationInbox).where(IntegrationInbox.source==REVIEWS,IntegrationInbox.event_key==row.id))
    if prior:
        if prior.payload['body_hash']!=body_hash:raise HTTPException(409,'Другое подтверждение уже получено')
        return {'review_id':prior.id,'status':prior.state,'duplicate':True}
    changed=db.execute(update(IntegrationInbox).where(IntegrationInbox.id==row.id,IntegrationInbox.state=='pending').values(state='receipt_pending'))
    if changed.rowcount!=1:raise HTTPException(409,'Приглашение уже использовано')
    row.payload={**row.payload,'staged_receipt_id':receipt.receipt_id}
    review=IntegrationInbox(id=uid(),source=REVIEWS,event_key=row.id,kind='privacy.reconsent_review',state='pending_review',
        payload={'deletion_request_id':deletion_id,'body_hash':body_hash,'receipt_id':receipt.receipt_id,
            'receipt_json':body.receipt_json,'signature':body.signature})
    db.add(review);db.flush()
    return {'review_id':review.id,'status':review.state,'duplicate':False}


def public_reviews(db,deletion_id):
    result=[]
    for row in db.scalars(select(IntegrationInbox).where(IntegrationInbox.source==REVIEWS,
            IntegrationInbox.payload['deletion_request_id'].as_string()==deletion_id).order_by(IntegrationInbox.created_at.desc())):
        body=ApprovalRequest(receipt_json=row.payload['receipt_json'],signature=row.payload['signature'])
        state=row.state
        try:receipt,_=verified_receipt(body)
        except HTTPException:
            receipt=Receipt.model_validate_json(body.receipt_json)
            if state=='pending_review':state='needs_new_invite'
        if state=='pending_review':
            try:checked(db,deletion_id,body)
            except HTTPException:state='needs_new_invite'
        result.append({'id':row.id,'state':state,'project_id':receipt.project_id,'new_request_id':receipt.new_request_id,
            'verified_at':receipt.verified_at,'consented_at':receipt.consented_at,'expires_at':receipt.expires_at,
            'consent_text':receipt.consent_text,'consent_version':receipt.consent_version,'result':row.payload.get('result')})
    return result


def approve_review(db,deletion_id,review_id,actor):
    row=db.get(IntegrationInbox,review_id)
    if not row or row.source!=REVIEWS or row.payload['deletion_request_id']!=deletion_id:
        raise HTTPException(404,'Подтверждение не найдено')
    body=ApprovalRequest(receipt_json=row.payload['receipt_json'],signature=row.payload['signature'])
    result=approve(db,deletion_id,body,actor)
    row.state='approved';row.profile_id=result['profile_id'];row.payload={**row.payload,'result':result}
    return result
