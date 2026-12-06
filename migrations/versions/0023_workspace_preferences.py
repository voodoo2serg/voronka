"""Personal workspace preferences. No business records or rights are changed."""
from alembic import op
import sqlalchemy as sa

revision = '0023'
down_revision = '0022'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('crm_workspace_preferences',
        sa.Column('staff_id', sa.BigInteger(), sa.ForeignKey('admins.telegram_id'), primary_key=True, nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('value', sa.JSON(), nullable=False),
    )
    op.create_table('crm_learner_reads',
        sa.Column('issuer', sa.String(500), primary_key=True, nullable=False),
        sa.Column('subject', sa.String(36), primary_key=True, nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('message_id', sa.String(36), nullable=False),
    )


def downgrade():
    # Empty CI databases can cycle; production records must never be discarded.
    connection=op.get_bind()
    for name in ['crm_workspace_preferences','crm_learner_reads']:
        if connection.scalar(sa.text('SELECT COUNT(*) FROM '+name)):
            raise RuntimeError('Сохраните личные настройки и отметки прочтения перед удалением таблиц')
    op.drop_table('crm_learner_reads')
    op.drop_table('crm_workspace_preferences')
