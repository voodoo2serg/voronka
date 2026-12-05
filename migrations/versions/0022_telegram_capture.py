"""Frozen additive Telegram staff forwarding schema; no legacy connection rewrites."""
import sqlalchemy as sa
from alembic import op
revision = '0022'
down_revision = '0021'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('crm_capture_receipts',
        sa.Column('id', sa.String(length=240), primary_key=True, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
    )
    op.create_table('crm_capture_bindings',
        sa.Column('id', sa.String(length=36), primary_key=True, nullable=False),
        sa.Column('connection_id', sa.String(length=36), sa.ForeignKey('connections.id'), primary_key=False, nullable=False),
        sa.Column('staff_id', sa.BigInteger(), sa.ForeignKey('admins.telegram_id'), primary_key=False, nullable=False),
        sa.Column('telegram_id', sa.BigInteger(), primary_key=False, nullable=True),
        sa.Column('active', sa.Boolean(), primary_key=False, nullable=False),
        sa.Column('work_mode', sa.Boolean(), primary_key=False, nullable=False),
        sa.Column('project_id', sa.String(length=36), sa.ForeignKey('projects.id'), primary_key=False, nullable=True),
        sa.Column('context', sa.JSON(), primary_key=False, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.UniqueConstraint('connection_id','telegram_id'),
        sa.UniqueConstraint('connection_id','staff_id'),
    )
    op.create_table('crm_capture_bots',
        sa.Column('connection_id', sa.String(length=36), sa.ForeignKey('connections.id'), primary_key=True, nullable=False),
        sa.Column('enabled', sa.Boolean(), primary_key=False, nullable=False),
        sa.Column('revision', sa.Integer(), primary_key=False, nullable=False),
    )
    op.create_table('crm_capture_project_bots',
        sa.Column('connection_id', sa.String(length=36), sa.ForeignKey('connections.id'), primary_key=True, nullable=False),
        sa.Column('project_id', sa.String(length=36), sa.ForeignKey('projects.id'), primary_key=True, nullable=False),
    )
    op.create_table('crm_capture_batches',
        sa.Column('id', sa.String(length=36), primary_key=True, nullable=False),
        sa.Column('binding_id', sa.String(length=36), sa.ForeignKey('crm_capture_bindings.id'), primary_key=False, nullable=False),
        sa.Column('source_key', sa.String(length=240), primary_key=False, nullable=False),
        sa.Column('person_id', sa.String(length=36), sa.ForeignKey('crm_persons.id'), primary_key=False, nullable=True),
        sa.Column('project_id', sa.String(length=36), sa.ForeignKey('projects.id'), primary_key=False, nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.UniqueConstraint('source_key'),
    )
    op.create_table('crm_capture_link_challenges',
        sa.Column('token_hash', sa.String(length=64), primary_key=True, nullable=False),
        sa.Column('binding_id', sa.String(length=36), sa.ForeignKey('crm_capture_bindings.id'), primary_key=False, nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
    )
    op.create_table('crm_capture_items',
        sa.Column('id', sa.String(length=36), primary_key=True, nullable=False),
        sa.Column('connection_id', sa.String(length=36), sa.ForeignKey('connections.id'), primary_key=False, nullable=False),
        sa.Column('binding_id', sa.String(length=36), sa.ForeignKey('crm_capture_bindings.id'), primary_key=False, nullable=False),
        sa.Column('staff_id', sa.BigInteger(), sa.ForeignKey('admins.telegram_id'), primary_key=False, nullable=False),
        sa.Column('update_id', sa.String(length=100), primary_key=False, nullable=False),
        sa.Column('batch_id', sa.String(length=36), sa.ForeignKey('crm_capture_batches.id'), primary_key=False, nullable=True),
        sa.Column('raw', sa.JSON(), primary_key=False, nullable=False),
        sa.Column('normalized', sa.JSON(), primary_key=False, nullable=False),
        sa.Column('project_id', sa.String(length=36), sa.ForeignKey('projects.id'), primary_key=False, nullable=True),
        sa.Column('person_id', sa.String(length=36), sa.ForeignKey('crm_persons.id'), primary_key=False, nullable=True),
        sa.Column('ticket_id', sa.String(length=36), primary_key=False, nullable=True),
        sa.Column('message_id', sa.String(length=36), primary_key=False, nullable=True),
        sa.Column('activity_id', sa.String(length=36), primary_key=False, nullable=True),
        sa.Column('direction', sa.String(length=20), primary_key=False, nullable=False),
        sa.Column('state', sa.String(length=30), primary_key=False, nullable=False),
        sa.Column('error', sa.String(length=80), primary_key=False, nullable=False),
        sa.Column('revision', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('attempts', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('media_pending', sa.Boolean(), primary_key=False, nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column('available_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.UniqueConstraint('connection_id','update_id'),
    )
    op.create_index('ix_crm_capture_items_connection_id', 'crm_capture_items', ['connection_id'])
    op.create_index('ix_crm_capture_items_media_pending', 'crm_capture_items', ['media_pending'])
    op.create_index('ix_crm_capture_items_project_id', 'crm_capture_items', ['project_id'])
    op.create_index('ix_crm_capture_items_staff_id', 'crm_capture_items', ['staff_id'])
    op.create_index('ix_crm_capture_items_state', 'crm_capture_items', ['state'])
    op.create_table('crm_capture_commands',
        sa.Column('id', sa.String(length=36), primary_key=True, nullable=False),
        sa.Column('item_id', sa.String(length=36), sa.ForeignKey('crm_capture_items.id'), primary_key=False, nullable=False),
        sa.Column('actor_id', sa.BigInteger(), sa.ForeignKey('admins.telegram_id'), primary_key=False, nullable=False),
        sa.Column('request_key', sa.String(length=100), primary_key=False, nullable=False),
        sa.Column('payload_hash', sa.String(length=64), primary_key=False, nullable=False),
        sa.Column('result', sa.JSON(), primary_key=False, nullable=False),
        sa.UniqueConstraint('item_id','request_key'),
    )

def downgrade():
    op.drop_table('crm_capture_commands')
    op.drop_table('crm_capture_items')
    op.drop_table('crm_capture_link_challenges')
    op.drop_table('crm_capture_batches')
    op.drop_table('crm_capture_project_bots')
    op.drop_table('crm_capture_bots')
    op.drop_table('crm_capture_bindings')
    op.drop_table('crm_capture_receipts')
