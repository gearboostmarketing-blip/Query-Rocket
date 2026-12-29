import logging
from datetime import date, timedelta

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from . import ubersuggest

log = logging.getLogger(__name__)


@shared_task(acks_late=True, time_limit=60 * 15)
def sync_site_keywords(link_id):
    from .models import UbersuggestLink
    link = UbersuggestLink.objects.select_related("site").filter(id=link_id).first()
    if not link:
        return "not linked"
    try:
        return ubersuggest.sync_link(link)
    except ubersuggest.UbersuggestError as exc:
        # filter().update: the link may have been changed to another project while this ran
        UbersuggestLink.objects.filter(id=link_id, project_id=link.project_id).update(last_error=str(exc)[:1000])
        return str(exc)


@shared_task(acks_late=True, time_limit=60 * 10)
def match_projects():
    """After connecting: read the project list, link sites with the same address, then pull their rankings."""
    from .models import UbersuggestLink
    try:
        ubersuggest.refresh_projects()
    except ubersuggest.UbersuggestError as exc:
        acct = ubersuggest.account()
        if acct:
            acct.last_error = str(exc)[:1000]
            acct.save(update_fields=["last_error"])
        return str(exc)
    links = list(UbersuggestLink.objects.values_list("id", flat=True))
    for link_id in links:
        sync_site_keywords.delay(link_id)
    return len(links)


@shared_task
def sync_due():
    from .models import UbersuggestLink
    acct = ubersuggest.account()
    if not acct or acct.signed_out:
        return 0
    try:
        ubersuggest.refresh_projects()
    except ubersuggest.UbersuggestError as exc:
        log.warning("Ubersuggest project list: %s", exc)
    due = UbersuggestLink.objects.filter(
        Q(last_synced_at__isnull=True) | Q(next_update__lte=date.today()) | Q(next_update__isnull=True) | ~Q(last_error="")
        | Q(last_synced_at__lt=timezone.now() - timedelta(days=8)))
    ids = list(due.values_list("id", flat=True))
    for link_id in ids:
        sync_site_keywords.delay(link_id)
    return len(ids)
