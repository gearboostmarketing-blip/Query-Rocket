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
        }, timeout=20)
    except connector.ConnectorError as exc:
        col.push_error = str(exc)
        col.save(update_fields=["push_error"])
        return col.push_error
    col.push_error, col.pushed_at = "", timezone.now()
    col.save(update_fields=["push_error", "pushed_at"])
    return ""
