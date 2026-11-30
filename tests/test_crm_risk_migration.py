import importlib.util
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

def test_0019_preserves_large_authors_and_refuses_lossy_downgrade(tmp_path):
    engine=sa.create_engine('sqlite:///'+str(tmp_path/'upgrade.db'))
    metadata=sa.MetaData()
    sa.Table('crm_connection_vault',metadata,sa.Column('id',sa.String(36),primary_key=True))
    sa.Table('crm_payment_checkouts',metadata,sa.Column('id',sa.String(36),primary_key=True))
    for name in ('crm_catalog_revisions','crm_catalog_publications','crm_catalog_actions'):
        sa.Table(name,metadata,sa.Column('id',sa.String(36),primary_key=True),sa.Column('actor_id',sa.Integer(),nullable=False))
    metadata.create_all(engine)
    spec=importlib.util.spec_from_file_location('risk_migration','migrations/versions/0019_risk_remediation.py')
    migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
    with engine.begin() as db:
        db.execute(sa.text("INSERT INTO crm_catalog_actions(id,actor_id) VALUES ('history',5000000000)"))
        with Operations.context(MigrationContext.configure(db)):
            migration.upgrade()
            columns={v['name']:v for v in sa.inspect(db).get_columns('crm_catalog_actions')}
            assert isinstance(columns['actor_id']['type'],sa.BigInteger)
            assert {'connection_id','next_poll_at','poll_attempts','poll_error'}<=columns.keys()
            assert db.execute(sa.text("SELECT actor_id FROM crm_catalog_actions WHERE id='history'")).scalar()==5000000000
            with pytest.raises(RuntimeError,match='64-bit'):migration.downgrade()
    engine.dispose()
