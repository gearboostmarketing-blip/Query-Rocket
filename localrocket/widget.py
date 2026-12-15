"""The reviews widget on the client's own website: the plugin shows recent good Google reviews with the
[query_rocket_reviews] shortcode. Reviews are sent to the plugin (no live call to Google from visitors' browsers)."""
from django.utils import timezone

from core import connector

from .models import GbpLink, Review, ReviewSettings

MIN_PLUGIN = "1.6.0"


def payload(client):
    s, _ = ReviewSettings.objects.get_or_create(client=client)
    link = GbpLink.objects.filter(client=client).first()
    rows = Review.objects.filter(client=client, rating__gte=s.widget_min_stars).exclude(text="").order_by("-created_at")[:s.widget_count]
    from .views import review_link
    return {"on": s.widget_on, "business": client.name, "rating": float(link.rating) if link and link.rating else None,
            "total": link.review_count if link else 0, "write_url": review_link(client),
            "reviews": [{"author": r.author[:80] or "Google user", "rating": r.rating, "text": r.text[:600],
                         "date": timezone.localtime(r.created_at).strftime("%b %Y"), "reply": (r.reply or "")[:400]} for r in rows]}


def push(client):
    """Send the widget's reviews to the main site's plugin. Returns "" or what went wrong."""
    s, _ = ReviewSettings.objects.get_or_create(client=client)
    site = client.main
    if not site or not connector._plugin_at_least(site, MIN_PLUGIN):
        s.widget_error = f"Needs the Query Rocket Connector plugin {MIN_PLUGIN}+ on the main site."
        s.save(update_fields=["widget_error"])
        return s.widget_error
    try:
        connector.call(site, "POST", "/reviews", payload(client), timeout=30)
        s.widget_pushed_at, s.widget_error = timezone.now(), ""
    except connector.ConnectorError as exc:
        s.widget_error = str(exc)[:300]
    s.save(update_fields=["widget_pushed_at", "widget_error"])
    return s.widget_error
