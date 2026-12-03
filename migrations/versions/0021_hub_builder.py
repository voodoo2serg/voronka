"""Add inactive Builder receipts with a frozen historical schema."""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "hub_builder_nonces",
        sa.Column("nonce", sa.String(36), primary_key=True),
        sa.Column("created", sa.Float(), nullable=False),
    )
    op.create_table(
        "hub_builder_receipts",
        sa.Column("operation_key", sa.String(100), primary_key=True),
        sa.Column("workspace", sa.String(100), nullable=False),
        sa.Column("scope", sa.String(100), nullable=False),
        sa.Column("actor", sa.String(150), nullable=False),
        sa.Column("plan_hash", sa.String(64), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.String(36), nullable=False),
        sa.Column("objects", sa.JSON(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("created", sa.Float(), nullable=False),
    )
    op.create_index(
        "ix_hub_builder_receipts_workspace", "hub_builder_receipts", ["workspace"]
    )
    op.create_index(
        "ix_hub_builder_receipts_resource_id", "hub_builder_receipts", ["resource_id"]
    )


def downgrade():
    db = op.get_bind()
    if (
        db.execute(sa.text("SELECT COUNT(*) FROM hub_builder_receipts")).scalar()
        or db.execute(sa.text("SELECT COUNT(*) FROM hub_builder_nonces")).scalar()
    ):
        raise RuntimeError("Preserve Builder drafts and audit; roll forward")
    op.drop_index(
        "ix_hub_builder_receipts_resource_id", table_name="hub_builder_receipts"
    )
    op.drop_index(
        "ix_hub_builder_receipts_workspace", table_name="hub_builder_receipts"
    )
    op.drop_table("hub_builder_receipts")
    op.drop_table("hub_builder_nonces")
