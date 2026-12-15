"""Pulls a client's Google Business Profile numbers and reviews."""
from datetime import datetime, timedelta

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.google import GoogleError

from . import gbp
from .models import GbpDaily, GbpLink, Review


def sync(link, days=35):
    if not (link.account and link.location_name):
        return "Pick the client's profile first."
    try:
        end = timezone.localdate() - timedelta(days=1)
        for day, row in gbp.daily(link.account, link.location_name, end - timedelta(days=days - 1), end).items():
            GbpDaily.objects.update_or_create(client=link.client, date=day, defaults={k: row.get(k, 0) for k in
                                              ("views", "calls", "directions", "website", "messages")})
        items, avg, total = gbp.reviews(link.account, link.account_name, link.location_name)
        for r in items:
            created = parse_datetime(r.get("createTime", "")) or timezone.now()
            reply = (r.get("reviewReply") or {})
            obj, made = Review.objects.get_or_create(client=link.client, review_id=r.get("reviewId", "")[:200], defaults={
                "author": ((r.get("reviewer") or {}).get("displayName") or "")[:200], "rating": Review.STARS.get(r.get("starRating"), 0),
                "text": r.get("comment", ""), "created_at": created})
            if reply.get("comment") and not obj.reply:
                obj.reply, obj.replied_at = reply["comment"], parse_datetime(reply.get("updateTime", "")) or created
                obj.save(update_fields=["reply", "replied_at"])
        link.rating, link.review_count = avg, total
        link.synced_at, link.error = timezone.now(), ""
        link.save(update_fields=["rating", "review_count", "synced_at", "error"])
        from .models import ReviewSettings
        if ReviewSettings.objects.filter(client=link.client, widget_on=True).exists():
            from . import widget
            widget.push(link.client)  # keep the website's reviews fresh
        return ""
    except GoogleError as exc:
        link.error = str(exc)[:1000]
        link.save(update_fields=["error"])
        return link.error


def sync_all():
    for link in GbpLink.objects.exclude(location_name="").select_related("account", "client"):
        sync(link, days=5)
