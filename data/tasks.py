"""Keeping first-party data tidy: old activity is deleted on a schedule (privacy and disk space)."""
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

EVENT_MONTHS = 25      # keep two full years of activity, for year-over-year
ANON_VISITOR_MONTHS = 13


@shared_task
def prune():
    from .models import Event, Visitor
    now = timezone.now()
    old = Event.objects.filter(ts__lt=now - timedelta(days=EVENT_MONTHS * 31))
    n_events = old.delete()[0]
    n_vis = Visitor.objects.filter(person__isnull=True, last_seen__lt=now - timedelta(days=ANON_VISITOR_MONTHS * 31)).delete()[0]
    return f"pruned {n_events} events, {n_vis} visitors"


@shared_task
def nightly_metrics():
    """Yesterday's numbers for every client, plus the two days before (late data from Google and Twilio)."""
    from . import metrics
    return metrics.rollup_all(days=3)


from . import tasks_reports  # noqa: E402,F401  (registers the monthly report drafts with Celery)
