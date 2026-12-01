"""Preserve history: widen authors; bind merchant credentials; schedule financial checks."""
from alembic import op
import sqlalchemy as sa
revision = "0019"
down_revision = "0018"

def upgrade():
    for table in ("crm_catalog_revisions", "crm_catalog_publications", "crm_catalog_actions"):
        with op.batch_alter_table(table) as batch:
            batch.alter_column("actor_id", existing_type=sa.Integer(), type_=sa.BigInteger(), existing_nullable=False)
    for table in ("crm_payment_checkouts", "crm_catalog_actions"):
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("connection_id", sa.String(36), nullable=True))
            batch.create_foreign_key("fk_"+table+"_connection", "crm_connection_vault", ["connection_id"], ["id"])
    with op.batch_alter_table("crm_catalog_actions") as batch:
        batch.add_column(sa.Column("next_poll_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("poll_attempts", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("poll_error", sa.String(120), nullable=False, server_default=""))
        batch.create_index("ix_crm_catalog_actions_next_poll_at", ["next_poll_at"])

def downgrade():
    bind=op.get_bind()
    for table in ("crm_catalog_revisions","crm_catalog_publications","crm_catalog_actions"):
        if bind.execute(sa.text("SELECT COUNT(*) FROM "+table+" WHERE actor_id < -2147483648 OR actor_id > 2147483647")).scalar():
            raise RuntimeError("Preserve 64-bit employee history; restore or roll forward")
    for table in ("crm_payment_checkouts","crm_catalog_actions"):
        if bind.execute(sa.text("SELECT COUNT(*) FROM "+table+" WHERE connection_id IS NOT NULL")).scalar():
            raise RuntimeError("Preserve historic merchant bindings; restore or roll forward")
    with op.batch_alter_table("crm_catalog_actions") as batch:
        batch.drop_index("ix_crm_catalog_actions_next_poll_at")
        batch.drop_column("poll_error")
        batch.drop_column("poll_attempts")
        batch.drop_column("next_poll_at")
    for table in ("crm_payment_checkouts","crm_catalog_actions"):
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint("fk_"+table+"_connection",type_="foreignkey")
            batch.drop_column("connection_id")
    for table in ("crm_catalog_revisions","crm_catalog_publications","crm_catalog_actions"):
        with op.batch_alter_table(table) as batch:
            batch.alter_column("actor_id",existing_type=sa.BigInteger(),type_=sa.Integer(),existing_nullable=False)
