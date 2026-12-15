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
    """Scheduled campaigns that are due, and automation steps that are due."""
    from . import hooks
    from .models import Campaign
    from .views import base_url
    for c in Campaign.objects.filter(status=Campaign.SCHEDULED, send_at__lte=timezone.now()):
        c.status = Campaign.SENDING
        c.save(update_fields=["status"])
        send_campaign_task.delay(c.id, base_url())
    return hooks.process_due(base_url())
