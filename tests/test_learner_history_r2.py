"""Large history uses identity-bound cursors; payments and reads stay private."""
from uuid import uuid4
from datetime import datetime,timezone
from unittest.mock import patch,AsyncMock
from sqlalchemy import update
from test_learner_cabinet import cabinet,send,ISSUER,SUBJECT,OTHER
from test_crm import crm,contact,order,product
from test_operational import system
from app.crm_models import OidcLink,Profile,Order
from app import inbox_service

def test_order_history_stable_ties_ownership_and_old_payment(cabinet):
    c=contact(cabinet);p=product(cabinet)
    with cabinet.db.begin() as db:
        db.add(OidcLink(id=str(uuid4()),issuer=ISSUER,subject=SUBJECT,person_id=db.get(Profile,c['id']).person_id,provisioning_status='linked'))
    expected=set()
    for i in range(205):expected.add(order(cabinet,c,p,request_key='history-order-'+str(i))['id'])
    with cabinet.db.begin() as db:db.execute(update(Order).values(created_at=datetime(2026,1,1,tzinfo=timezone.utc)))
    first=send(cabinet).json()
    assert len(first['orders'])==200 and first['orders_cursor']
    token=first['orders_cursor']
    assert send(cabinet,'history',kind='orders',cursor=token,subject=OTHER).status_code==422
    assert send(cabinet,'history',kind='messages',cursor=token).status_code==422
    assert send(cabinet,'history',kind='orders',cursor=token+'x').status_code==422
    second=send(cabinet,'history',kind='orders',cursor=token).json()
    assert len(second['items'])==5 and second['next_cursor'] is None
    assert {r['id'] for r in first['orders']}|{r['id'] for r in second['items']}==expected
    assert not ({r['id'] for r in first['orders']}&{r['id'] for r in second['items']})
    old=second['items'][-1]['id']
    from app.crm_models import AccessGrant
    with cabinet.db.begin() as db:
        record=db.get(Order,old);record.snapshot={**record.snapshot,'config':{'site_course_id':'old-course'}}
        db.add(AccessGrant(id=str(uuid4()),order_id=old,resource='old-course',capability='course.view',min_paid_percent=0))
    courses=send(cabinet).json()['courses']
    restored=next(r for r in courses if r['id']=='old-course')
    assert restored['title']==next(r['title'] for r in second['items'] if r['id']==old)
    assert restored['lms_course_id']=='old-course'
    assert send(cabinet,subject=OTHER).json()['courses']==[]
    with patch('app.yookassa.checkout',AsyncMock(return_value={'url':'https://payment.example.test/checkout'})) as checkout:
        r=send(cabinet,'pay',order_id=old,request_id=str(uuid4()))
        assert r.status_code==200,r.text
        checkout.assert_awaited_once()

def test_message_history_unread_and_foreign_read(cabinet):
    sent=send(cabinet,'message',text='Первый вопрос',request_id=str(uuid4())).json()
    tid=sent['ticket_id']
    with cabinet.db.begin() as db:
        from app.inbox_models import WorkTicket
        ticket=db.get(WorkTicket,tid)
        for i in range(105):
            inbox_service.append(db,person_id=ticket.person_id,project_id=ticket.project_id,category='communication',topic=ticket.topic,subject=ticket.subject,source_key='history-message-'+str(i),source_type='learner_cabinet',source_id=str(uuid4()),direction='outbound',channel='web',body='Ответ '+str(i))
    first=send(cabinet).json()
    assert len(first['messages'])==100 and first['messages_cursor'] and first['unread_count']==105
    page=send(cabinet,'history',kind='messages',cursor=first['messages_cursor']).json()
    assert len(page['items'])==6 and page['next_cursor'] is None
    latest=first['messages'][-1]['id']
    assert send(cabinet,'read',message_id=latest,subject=OTHER).status_code==404
    assert send(cabinet,'read',message_id=latest).status_code==200
    assert send(cabinet).json()['unread_count']==0
    assert send(cabinet,'read',message_id=first['messages'][0]['id']).status_code==200
    assert send(cabinet).json()['unread_count']==0
