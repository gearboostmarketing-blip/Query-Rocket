"""WooCommerce transactional and owner SMS using Lead Rocket's existing Twilio transport."""
import logging
from decimal import Decimal, InvalidOperation

from . import twilio
from .models import TrackingNumber

logger = logging.getLogger(__name__)


def send_order_messages(site, payload, settings):
    """Send enabled order messages. Return how many sends were attempted (never test-sends)."""
    client = site.client
    if client is None or not twilio.configured():
        return 0
    customer_on = getattr(settings, "TWILIO_WOOCOMMERCE_CUSTOMER_ENABLED", False)
    owner_on = getattr(settings, "TWILIO_WOOCOMMERCE_OWNER_ENABLED", False)
    if not customer_on and not owner_on:
        return 0

    sender = TrackingNumber.objects.filter(client=client, active=True).order_by("id").first()
    if not sender:
        return 0
    order_number = str(payload.get("order") or "")[:40]
    if not order_number:
        return 0
    currency = str(payload.get("currency") or "")[:3]
    try:
        total = Decimal(str(payload.get("total", "0")))
        if not total.is_finite() or total < 0:
            return 0
        amount = f"{total:.2f} {currency}".strip()
    except (InvalidOperation, ValueError, TypeError):
        return 0

    attempted = 0
    if customer_on:
        recipient = twilio.e164(str(payload.get("phone") or ""))
        if recipient:
            body = f"Thanks for your order #{order_number} with {client.name}. We received it."
            try:
                twilio.send_text(sender.number, recipient, body[:600])
                attempted += 1
            except twilio.TwilioError:
                logger.exception("WooCommerce customer SMS failed for site %s", site.id)

    if owner_on:
        recipient = twilio.e164(getattr(settings, "TWILIO_WOOCOMMERCE_OWNER_PHONE", ""))
        if recipient:
            body = f"New order #{order_number} for {client.name}: {amount}."
            try:
                twilio.send_text(sender.number, recipient, body[:600])
                attempted += 1
            except twilio.TwilioError:
                logger.exception("WooCommerce owner SMS failed for site %s", site.id)
    return attempted
