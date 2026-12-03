"""Add inactive Builder receipts; never delete existing drafts or history."""

from alembic import op
from app.hub_builder_models import HubBuilderNonce, HubBuilderReceipt

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade():
    for model in [HubBuilderNonce, HubBuilderReceipt]:
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    raise RuntimeError("Preserve Builder snapshots and receipts; roll forward")
