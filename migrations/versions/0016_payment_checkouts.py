"""Frozen checkout schema at revision 0016; merchant binding arrives in 0019."""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"


def upgrade():
    op.create_table(
        "crm_payment_checkouts",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("order_id", sa.String(36), sa.ForeignKey("crm_orders.id"), nullable=False),
        sa.Column("invoice_id", sa.String(36), sa.ForeignKey("crm_invoices.id"), nullable=False),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("shop_id", sa.String(100), nullable=False),
        sa.Column("request_payload", sa.JSON(), nullable=False),
        sa.Column("external_id", sa.String(100), nullable=True),
        sa.Column("confirmation_url", sa.Text(), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("invoice_id"),
        sa.UniqueConstraint("order_id", "request_key"),
        sa.UniqueConstraint("provider", "external_id"),
    )
    op.create_index("ix_crm_payment_checkouts_order_id", "crm_payment_checkouts", ["order_id"])


def downgrade():
    op.drop_index("ix_crm_payment_checkouts_order_id", table_name="crm_payment_checkouts")
    op.drop_table("crm_payment_checkouts")
