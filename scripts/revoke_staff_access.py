"""Targeted revocation. Defaults to preview; passwords/history are never changed."""
import argparse
from sqlalchemy import select
from app.db import Session,Admin
from app.crm_models import Account,OidcLink
from app import auth
from app.crm_service import audit

def revoke(factory,account_ids,*,apply=False):
    result=[]
    with factory.begin() as db:
        for ident in sorted(set(account_ids)):
            account=db.get(Account,ident)
            if not account:
                raise ValueError("Account not found")
            admin=db.scalar(select(Admin).where(Admin.telegram_id==account.admin_id).with_for_update())
            if not admin or admin.role=="owner":
                raise ValueError("Owner accounts are protected")
            links=list(db.scalars(select(OidcLink).where(OidcLink.account_id==ident)))
            result.append({"account_id":ident,"login":account.login,"active":admin.active,"links":len(links),"admin_id":admin.telegram_id})
            if apply:
                admin.active=False
                for link in links:link.provisioning_status="revoked"
                audit(db,admin,"staff.explicitly_revoked",account_id=ident)
    if apply:
        for row in result:
            auth.revoke_sessions(row["admin_id"])
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id",action="append",required=True)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    import json
    print(json.dumps({"applied":args.apply,"accounts":revoke(Session,args.account_id,apply=args.apply)},ensure_ascii=False))

if __name__=="__main__":main()
