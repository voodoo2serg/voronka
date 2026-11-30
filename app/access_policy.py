"""One policy used by reads, grant creation, entitlement decisions and certificates."""
from datetime import timezone
from app.db import now

def access_reasons(order, grant, financial, capability=None):
    reasons = []
    if grant is None:
        reasons.append("no_grant")
    if order.state != "open":
        reasons.append("order_inactive")
    if grant is not None:
        expiry = grant.expires_at
        if expiry and expiry.replace(tzinfo=expiry.tzinfo or timezone.utc) <= now():
            reasons.append("expired")
        if financial["paid_minor"] * 100 < order.total_minor * grant.min_paid_percent:
            reasons.append("payment_required")
    if (capability or (grant.capability if grant else "")) == "certificate.issue":
        if not financial["fully_paid"]:
            reasons.append("full_payment_required")
        if not order.academic_complete:
            reasons.append("academic_completion_required")
    return reasons
