"""Administrative awards do not create orders, payments, enrollments or fake grades."""
import hashlib
from fastapi import HTTPException
from sqlalchemy import select
from app import course_launch,course_workspace
from app.crm_models import IntegrationInbox,IntegrationOutbox,Profile,Interaction,Person
from app.crm_service import get_profile,project_access,uid
from app.learning_workspace_models import CoursePublication,CourseWorkspace


def current_publication(db,pid,course_id,publication_id):
    course_workspace.binding(db,pid,course_id)
    row=db.get(CoursePublication,publication_id)
    workspace=db.get(CourseWorkspace,row.workspace_id) if row else None
    if not workspace or workspace.project_id!=pid or workspace.course_id!=course_id:raise HTTPException(404,'Публикация курса недоступна')
    if workspace.published_id!=publication_id:raise HTTPException(409,'Курс опубликован заново. Обновите список шаблонов.')
    if row.sha256!=course_workspace.digest(row.content):raise HTTPException(503,'Не удалось подтвердить публикацию курса')
    return row


def full_name(value):
    name=' '.join(value.split())
    if not 3<=len(name)<=150 or len(name.split())<2 or not all(c.isalpha() or c in " -’'" for c in name):
        raise HTTPException(422,'Введите фамилию и имя без цифр; отчество — по желанию')
    return name


def prior_certificate(db,person_id,course_id):
    key='certificate:'+hashlib.sha256((person_id+':'+course_id).encode()).hexdigest()
    return db.scalar(select(IntegrationInbox).where(IntegrationInbox.source=='certificates',IntegrationInbox.event_key==key))


def native_eligible(db,profile,course_id):
    if not profile.email:return False
    return any(p.id==profile.id and grant.resource==course_id for p,order,grant in course_launch.eligible(db,profile.email or ''))


def issue_one(db,admin,pid,course_id,publication,template,profile_id,name,grade,confirm_completion):
    profile=get_profile(db,admin,profile_id)
    if profile.project_id!=pid:raise HTTPException(404,'Человек относится к другому проекту')
    if not profile.person_id:raise HTTPException(409,'Контакт ещё не связан с карточкой человека')
    if not db.scalar(select(Person).where(Person.id==profile.person_id).with_for_update()):raise HTTPException(404,'Человек не найден')
    from app.privacy_guard import assert_allowed
    if profile.email:assert_allowed(db,email=profile.email)
    name=full_name(name or profile.name)
    existing=prior_certificate(db,profile.person_id,course_id)
    if existing:
        project_access(db,admin,existing.payload['project_id'])
        if existing.state!='issued':raise HTTPException(409,'Сертификат отозван. Исправление оформляется отдельно.')
        if existing.payload['full_name']!=name:raise HTTPException(409,'Сертификат уже выдан с другим ФИО; история не перезаписывается')
        return existing,True
    snapshot={'publication_id':publication.id,'template_id':template['id'],'definition':template}
    if native_eligible(db,profile,course_id):
        row=course_launch.issue(db,profile.email,course_id,name,template=snapshot,grade=grade,actor_id=admin.telegram_id)
    else:
        if not confirm_completion:raise HTTPException(409,'Подтвердите окончание курса для ручной выдачи')
        row=course_launch.create_certificate(db,profile,course_id,name,email=profile.email or '',course_title=publication.content['title'],
            template=snapshot,grade=grade,actor_id=admin.telegram_id,basis='staff_confirmation')
    return row,False


def queue_email(db,row):
    from app import integrations
    email=row.payload.get('email','')
    if not email:raise HTTPException(422,'У человека не указан email; сертификат можно скачать')
    certificate=course_launch.certificate_public(row)
    return integrations.enqueue_event(db,destination=integrations.DEST_SOLO,kind='certificate.delivery_requested',
        event_id='certificate_delivery:'+row.id,correlation_id=row.id,
        payload={'certificate':certificate,'email':email,'sha256':course_workspace.digest(certificate),'project_id':row.payload['project_id']})


def delivery_state(db,row):
    receipt=db.scalar(select(Interaction).where(Interaction.kind=='certificate.delivery',
        Interaction.payload['certificate_id'].as_string()==row.id).order_by(Interaction.created_at.desc()).limit(1))
    if receipt:return receipt.payload.get('status','unknown')
    queued=db.scalar(select(IntegrationOutbox).where(IntegrationOutbox.event_id=='certificate_delivery:'+row.id))
    return 'queued' if queued and queued.state not in {'failed','dead'} else 'failed' if queued else 'not_requested'


def learner_certificates(db,value,certificate_id=None):
    from app import learner_cabinet as cabinet
    from app.crm_models import Order
    person=cabinet.person_for(db,value)
    people={person.id} if person else set()
    profiles=select(Profile.person_id).join(Order,Order.profile_id==Profile.id).where(Order.id.in_(cabinet.owned_order_query(value,person).with_only_columns(Order.id)))
    people.update(p for p in db.scalars(profiles) if p)
    query=select(IntegrationInbox).where(IntegrationInbox.source=='certificates',IntegrationInbox.state=='issued',IntegrationInbox.payload['person_id'].as_string().in_(people))
    if certificate_id:query=query.where(IntegrationInbox.id==certificate_id)
    rows=[row for row in db.scalars(query.order_by(IntegrationInbox.created_at.desc())) if course_launch.certificate_available(db,row)]
    if certificate_id:
        if not rows:raise HTTPException(404,'Сертификат не найден')
        row=rows[0]
        return {'certificate':course_launch.certificate_public(row),'email':row.payload.get('email','')}
    return {'items':[course_launch.certificate_public(row) for row in rows]}
