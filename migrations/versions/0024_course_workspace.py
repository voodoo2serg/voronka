"""Course drafts, pinned materials and immutable certificate-template publications."""
from alembic import op
import sqlalchemy as sa
revision='0024'
down_revision='0023'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('crm_course_workspaces',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('projects.id'),nullable=False),
        sa.Column('course_id',sa.String(200),nullable=False),
        sa.Column('revision',sa.Integer(),nullable=False),
        sa.Column('draft',sa.JSON(),nullable=False),
        sa.Column('published_id',sa.String(36),nullable=True),
        sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False),
        sa.UniqueConstraint('project_id','course_id',name='uq_course_workspace'))
    op.create_index('ix_crm_course_workspaces_project_id','crm_course_workspaces',['project_id'])
    op.create_table('crm_course_publications',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('workspace_id',sa.String(36),sa.ForeignKey('crm_course_workspaces.id'),nullable=False),
        sa.Column('revision',sa.Integer(),nullable=False),
        sa.Column('schema_version',sa.String(40),nullable=False),
        sa.Column('content',sa.JSON(),nullable=False),
        sa.Column('sha256',sa.String(64),nullable=False),
        sa.Column('actor_id',sa.BigInteger(),sa.ForeignKey('admins.telegram_id'),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),
        sa.UniqueConstraint('workspace_id','revision',name='uq_course_publication'))
    op.create_index('ix_crm_course_publications_workspace_id','crm_course_publications',['workspace_id'])


def downgrade():
    if any(op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM '+name)) for name in ['crm_course_workspaces','crm_course_publications']):
        raise RuntimeError('Course materials and certificate history must be preserved; roll forward')
    op.drop_table('crm_course_publications')
    op.drop_table('crm_course_workspaces')
