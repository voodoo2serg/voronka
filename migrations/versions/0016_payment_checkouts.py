"""Durable YooKassa checkout intents. No existing money rows are changed."""
from alembic import op
from app.crm_models import PaymentCheckout

revision = "0016"
down_revision = "0015"


def upgrade():
    PaymentCheckout.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    PaymentCheckout.__table__.drop(op.get_bind(), checkfirst=True)
