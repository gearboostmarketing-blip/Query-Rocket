"""Tells a site's WordPress plugin whether to collect, how to ask for consent, and where to send events."""
from django.utils import timezone

from core import connector

PLUGIN_MIN = "1.4.0"


def plugin_supports(site):
    return connector._plugin_at_least(site, PLUGIN_MIN)


def push(col):
    """Send the collector's settings to the plugin. Returns "" on success, else what went wrong."""
    site = col.site
    if not plugin_supports(site):
        col.push_error = f"Update the Query Rocket Connector plugin to {PLUGIN_MIN} or newer."
        col.save(update_fields=["push_error"])
        return col.push_error
    try:
        connector.call(site, "POST", "/collect-config", {
            "enabled": col.enabled, "consent": col.consent_mode, "hub": col.hub_url, "site_id": site.id,
            **numbers_for(site.client),
        }, timeout=20)
    except connector.ConnectorError as exc:
        col.push_error = str(exc)
        col.save(update_fields=["push_error"])
        return col.push_error
    col.push_error, col.pushed_at = "", timezone.now()
    col.save(update_fields=["push_error", "pushed_at"])
    return ""


def numbers_for(client):
    """{"numbers": {medium: "+1..."}, "business": "+1..."} when the client swaps tracking numbers on its site."""
    try:
        from crm.models import PhoneSettings, TrackingNumber
    except ImportError:
        return {}
    ps = PhoneSettings.objects.filter(client=client).first() if client else None
    if not ps or not ps.swap_on_site or not ps.business_number or "crm" not in (client.areas or []):
        return {"numbers": {}, "business": ""}
    nums = {t.source: t.number for t in TrackingNumber.objects.filter(client=client, active=True, source__in=TrackingNumber.WEB)}
    return {"numbers": nums, "business": ps.business_number}
