from test_service_catalog import service,seller,publication,acceptance,signed  # noqa:F401
from test_crm import crm  # noqa:F401
from test_operational import system  # noqa:F401
from app import catalog
from app.crm_models import Order,Product
from app.catalog_models import CatalogPublication
from sqlalchemy import select


def test_stale_price_publication_rejected_and_old_order_keeps_snapshot(crm,service,monkeypatch):
    first=publication(crm,service)
    body={'operation':'prepare','revision_id':service['id'],'publication_id':first['id'],'email':'buyer@example.test','request_key':'r4-price-snapshot','acceptance':acceptance(service,first)}
    prepared=signed(crm,monkeypatch,body);assert prepared.status_code==200,prepared.text
    oid=prepared.json()['order_id']
    with crm.db() as db:
        order=db.get(Order,oid);snapshot=order.snapshot;total=order.total_minor
    newer=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'product_id':service['product_id'],'service':{**service['service'],'price_minor':199000}}).json()
    data={'revision_ids':[newer['id']],'seller':seller(),'expected_version':0}
    assert crm.client.post('/api/crm/projects/p/catalog/publications',json=data).status_code==409
    with crm.db() as db:
        assert len(list(db.scalars(select(CatalogPublication))))==1
        assert db.get(Product,service['product_id']).price_minor==10001
    pending=crm.client.post('/api/crm/projects/p/catalog/publications',json={**data,'expected_version':1});assert pending.status_code==200,pending.text
    with crm.db.begin() as db:catalog.acknowledge(db,pending.json()['id'],pending.json()['sha256'])
    with crm.db() as db:
        assert db.get(Product,service['product_id']).price_minor==199000
        assert db.get(Order,oid).snapshot==snapshot
        assert db.get(Order,oid).total_minor==total
    old_link=crm.client.post('/api/crm/projects/p/catalog/links',json={'revision_id':service['id'],'publication_id':first['id'],'order_id':oid})
    assert old_link.status_code==200,old_link.text
    assert old_link.json()['url'].startswith('https://solo-pr.ru/pay/')


def test_new_catalog_revision_can_keep_other_published_services(crm,service):
    second=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'service':{**service['service'],'name':'Вторая услуга'}}).json()
    first=crm.client.post('/api/crm/projects/p/catalog/publications',json={'revision_ids':[service['id'],second['id']],'seller':seller(),'expected_version':0});assert first.status_code==200,first.text
    with crm.db.begin() as db:catalog.acknowledge(db,first.json()['id'],first.json()['sha256'])
    newer=crm.client.post('/api/crm/projects/p/catalog/drafts',json={'product_id':service['product_id'],'service':{**service['service'],'price_minor':199000}}).json()
    pending=crm.client.post('/api/crm/projects/p/catalog/publications',json={'revision_ids':[newer['id'],second['id']],'seller':seller(),'expected_version':1});assert pending.status_code==200,pending.text
    with crm.db() as db:
        publication=db.get(CatalogPublication,pending.json()['id'])
        assert {item['id'] for item in publication.payload['items']}=={newer['id'],second['id']}
