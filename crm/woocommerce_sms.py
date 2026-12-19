"""Paid WooCommerce order messages through Lead Rocket's existing Twilio transport."""
import logging
import re
from decimal import Decimal, InvalidOperation

from . import twilio
from .models import TrackingNumber

logger = logging.getLogger(__name__)


def _value(raw, limit=700):
    """Normalize untrusted order text before placing it in an SMS."""
    return re.sub(r"\s+", " ", str(raw or "")).strip()[:limit]


def _render(template, values):
    text = str(template or "")
    for key, value in values.items():
        text = text.replace("{" + key + "}", _value(value, 700))
    return text.strip()[:1500]


def send_order_messages(site, payload, settings):
    """Send configured messages after WooCommerce confirms payment."""
    client = site.client
    if client is None or not twilio.configured() or str(payload.get("paid", "")).lower() not in ("1", "true", "yes"):
        return 0
    customer_on = getattr(settings, "TWILIO_WOOCOMMERCE_CUSTOMER_ENABLED", False)
    owner_on = getattr(settings, "TWILIO_WOOCOMMERCE_OWNER_ENABLED", False)
    if not customer_on and not owner_on:
        return 0

    sender = TrackingNumber.objects.filter(client=client, active=True).order_by("id").first()
    if not sender:
        return 0
    order_number = _value(payload.get("order"), 40)
    if not order_number:
        return 0
    currency = _value(payload.get("currency"), 3)
    try:
        total = Decimal(str(payload.get("total", "0")))
        if not total.is_finite() or total < 0:
            return 0
        amount = f"{total:.2f}"
    except (InvalidOperation, ValueError, TypeError):
        return 0

    products = _value(payload.get("products"), 700) or "No product details provided"
    address = _value(payload.get("shipping_address"), 500) or "No shipping address provided"
    name = _value(payload.get("name"), 120) or "Customer"
    values = {
        "name": name, "shipping_address": address, "products": products,
        "order": order_number, "total": amount, "currency": currency,
        "business": client.name, "paid": "Yes — payment received",
    }

    attempted = 0
    if customer_on:
        recipient = twilio.e164(str(payload.get("phone") or ""))
        if recipient:
            body = _render(getattr(settings, "TWILIO_WOOCOMMERCE_CUSTOMER_TEMPLATE", ""), values)
            if body:
                try:
                    twilio.send_text(sender.number, recipient, body, max_length=1500)
                    attempted += 1
                except twilio.TwilioError:
                    logger.exception("WooCommerce customer SMS failed for site %s", site.id)

    if owner_on:
        recipient = twilio.e164(getattr(settings, "TWILIO_WOOCOMMERCE_OWNER_PHONE", ""))
        if recipient:
            body = _render(getattr(settings, "TWILIO_WOOCOMMERCE_OWNER_TEMPLATE", ""), values)
            if body:
                try:
                    twilio.send_text(sender.number, recipient, body, max_length=1500)
                    attempted += 1
                except twilio.TwilioError:
                    logger.exception("WooCommerce owner SMS failed for site %s", site.id)
    return attempted
