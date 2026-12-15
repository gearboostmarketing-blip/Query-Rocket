from celery import shared_task
from django.utils import timezone


@shared_task
def send_campaign_task(campaign_id, base):
    from . import sending
    from .models import Campaign
    c = Campaign.objects.select_related("client", "design", "domain").filter(id=campaign_id).first()
    if c and c.status in (Campaign.SENDING, Campaign.SCHEDULED):
        return sending.send_campaign(c, base)


@shared_task
def every_few_minutes():
    """Scheduled campaigns that are due; campaigns whose worker stopped (or whose A/B test is ready to pick a winner);
    temporary failures to retry; and automation steps that are due."""
    from datetime import timedelta
    from . import hooks, sending
    from .models import Campaign
    from .views import base_url
    now = timezone.now()
    for c in Campaign.objects.filter(status=Campaign.SCHEDULED, send_at__lte=now):
        c.status, c.heartbeat_at = Campaign.SENDING, now
        c.save(update_fields=["status", "heartbeat_at"])
        send_campaign_task.delay(c.id, base_url())
    stale = now - timedelta(minutes=10)
    for c in Campaign.objects.filter(status=Campaign.SENDING).exclude(heartbeat_at__gt=stale):
        if c.ab_test_sent_at and not c.ab_winner and c.ab_test_sent_at + timedelta(hours=c.ab_hours) > now:
            continue  # still waiting for the A/B test
        c.heartbeat_at = now
        c.save(update_fields=["heartbeat_at"])
        send_campaign_task.delay(c.id, base_url())
    sending.retry_failed(base_url())
    return hooks.process_due(base_url())
