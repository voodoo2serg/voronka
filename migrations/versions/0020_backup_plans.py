"""Owner backup schedules and durable run history; no production records removed."""
from alembic import op
import sqlalchemy as sa
revision='0020'
down_revision='0019'

def upgrade():
    op.create_table('crm_backup_plans',sa.Column('id',sa.String(40),primary_key=True),sa.Column('revision',sa.Integer(),nullable=False),sa.Column('settings',sa.JSON(),nullable=False),sa.Column('secrets_blob',sa.Text(),nullable=True),sa.Column('updated_by',sa.BigInteger(),nullable=True),sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False))
    op.create_table('crm_backup_runs',sa.Column('id',sa.String(36),primary_key=True),sa.Column('request_key',sa.String(140),nullable=False),sa.Column('kind',sa.String(24),nullable=False),sa.Column('state',sa.String(24),nullable=False),sa.Column('plan_revision',sa.Integer(),nullable=False),sa.Column('plan_snapshot',sa.JSON(),nullable=False),sa.Column('created_by',sa.BigInteger(),nullable=True),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('started_at',sa.DateTime(timezone=True),nullable=True),sa.Column('finished_at',sa.DateTime(timezone=True),nullable=True),sa.Column('lease_id',sa.String(64),nullable=True),sa.Column('summary',sa.JSON(),nullable=False),sa.Column('error_code',sa.String(80),nullable=True),sa.UniqueConstraint('request_key',name='uq_backup_request'))
    op.create_index('ix_crm_backup_runs_state','crm_backup_runs',['state'])

def downgrade():
    if op.get_bind().execute(sa.text('SELECT COUNT(*) FROM crm_backup_runs')).scalar():
        raise RuntimeError('Backup history must be preserved; roll forward or restore an explicit snapshot')
    op.drop_index('ix_crm_backup_runs_state',table_name='crm_backup_runs');op.drop_table('crm_backup_runs');op.drop_table('crm_backup_plans')
