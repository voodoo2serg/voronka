"""Resolve an existing channel identity. Telegram group membership is never a DM."""
from sqlalchemy import select

from app.db import Admin, Connection, Funnel, Identity, Version


def delivery_identity(db, run, current, node):
    channel=node.get('delivery_channel');target_id=node.get('delivery_connection_id')
    if not channel and not target_id:return current
    version=db.get(Version,run.version_id);funnel=db.get(Funnel,version.funnel_id)
    target=db.get(Connection,target_id or current.connection_id)
    if not target or not target.active or target.project_id!=funnel.project_id or channel and target.platform!=channel:
        return None
    if target.role=='channel':return None
    identity=db.scalar(select(Identity).where(Identity.contact_id==current.contact_id,Identity.connection_id==target.id))
    if not identity:return None
    profile_id=(run.state or {}).get('_r3_profile_id')
    if profile_id:
        from app.crm_models import Profile
        from app.crm_service import available_identity, project_access
        profile=db.get(Profile,profile_id);admin=db.get(Admin,(run.state or {}).get('_r3_actor_id'))
        if not profile or not admin or not admin.active:return None
        try:project_access(db,admin,funnel.project_id)
        except Exception:return None
        if admin.role!='owner' and target.id not in admin.connection_ids:return None
        recipient,_=available_identity(db,profile,target.id)
        if not recipient or str(recipient.chat_id)!=str(identity.chat_id):return None
    return identity
