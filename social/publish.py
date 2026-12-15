"""Sends due posts. Only approved calendar items are ever published, and each goes to each account once."""
from django.utils import timezone

from . import platforms
from .models import Account, Publication

MAX_ATTEMPTS = 3


def publish(pub):
    item, acct = pub.item, pub.account
    if item.status not in (item.APPROVED, item.DONE):
        pub.status, pub.error = Publication.FAILED, "Not approved, so not published."
        pub.save(update_fields=["status", "error"])
        return False
    if item.body_format == "html":
        from content import html as content_html
        text = content_html.text_of(item.body) or item.title
    else:
        text = platforms.plain(item.body or item.title)
    pub.attempts += 1
    try:
        if acct.platform == "facebook":
            pid, url = platforms.publish_facebook(acct, text, pub.link_url, pub.image_url)
        elif acct.platform == "instagram":
            pid, url = platforms.publish_instagram(acct, text, pub.image_url)
        elif acct.platform == "linkedin":
            pid, url = platforms.publish_linkedin(acct, text, pub.link_url)
        elif acct.platform == "gbp":
            pid, url = platforms.publish_gbp(acct.client, text, pub.link_url, pub.image_url)
        else:
            raise platforms.PublishError("Unknown platform.")
        pub.status, pub.external_id, pub.url, pub.error, pub.published_at = Publication.PUBLISHED, pid[:200], url[:1000], "", timezone.now()
    except Exception as exc:
        pub.error = str(exc)[:1000]
        pub.status = Publication.FAILED if pub.attempts >= MAX_ATTEMPTS or isinstance(exc, platforms.PublishError) else Publication.QUEUED
    pub.save()
    # Every account it was meant for has it: the calendar item is published.
    if pub.status == Publication.PUBLISHED and not item.publications.exclude(status=Publication.PUBLISHED).exists():
        item.status = item.DONE
        item.published_url = item.published_url or pub.url
        item.save(update_fields=["status", "published_url"])
        from content import slots
        slots.tick_checklist(item.client, item.due.replace(day=1))
    return pub.status == Publication.PUBLISHED


def due(now=None):
    now = now or timezone.now()
    # A worker that died mid-send: don't guess whether it went out. Mark it so a person checks before retrying.
    Publication.objects.filter(status="sending", scheduled_at__lte=now - timezone.timedelta(minutes=15)).update(
        status=Publication.FAILED, error="Stopped mid-send. Check the page before pressing Try again, it may already be posted.")
    n = 0
    for pub in Publication.objects.filter(status=Publication.QUEUED, scheduled_at__lte=now).select_related("item", "account", "account__client"):
        # Claim it first, so two workers never post the same thing twice.
        if not Publication.objects.filter(id=pub.id, status=Publication.QUEUED).update(status="sending"):
            continue
        pub.status = "sending"
        n += int(publish(pub))
    return n


def gbp_account(client):
    """Clients with a linked Google profile get a GBP 'account' to publish to, made on demand."""
    from localrocket.models import GbpLink
    gl = GbpLink.objects.filter(client=client).exclude(location_name="").first()
    if not gl:
        return None
    acct, _ = Account.objects.get_or_create(client=client, platform="gbp", external_id=gl.location_name, defaults={"name": gl.title or "Google profile"})
    return acct
