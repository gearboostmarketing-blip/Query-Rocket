"""Who gets an email, sending it once, and the rules that keep every client's sending healthy."""
import logging
from datetime import timedelta

from django.core import signing
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from data.models import Event

from . import render, ses
from .models import Campaign, Send, Settings, Subscription

log = logging.getLogger(__name__)
SALT = "qr-unsubscribe"
BOUNCE_LIMIT = 0.05      # 5% of the last 1,000 sends bounced: pause
COMPLAINT_LIMIT = 0.001  # 0.1% marked as spam: pause (Gmail and Yahoo's line is 0.3%)


def unsubscribe_token(sub):
    return signing.dumps({"s": sub.id}, salt=SALT)


def read_token(token):
    try:
        return signing.loads(token, salt=SALT, max_age=60 * 60 * 24 * 400).get("s")
    except signing.BadSignature:
        return None


def audience(campaign):
    """Subscribed people for a campaign. Unsubscribed, bounced and complained are never included."""
    subs = Subscription.objects.filter(client=campaign.client, status=Subscription.SUBSCRIBED).select_related("person")
    people = [s for s in subs if s.person.email_hash]
    if campaign.audience == "customers" or campaign.audience == "leads":
        try:
            from crm.models import Lead
            won = set(Lead.objects.filter(client=campaign.client, stage=Lead.WON).values_list("person_id", flat=True))
        except ImportError:
            won = set()
        won |= set(Event.objects.filter(client=campaign.client, kind=Event.ORDER).exclude(person=None).values_list("person_id", flat=True))
        people = [s for s in people if (s.person_id in won) == (campaign.audience == "customers")]
    elif campaign.audience == "quiet":
        cutoff = timezone.now() - timedelta(days=90)
        people = [s for s in people if s.person.last_seen < cutoff]
    elif campaign.audience == "tag":
        people = [s for s in people if campaign.tag and campaign.tag in (s.tags or [])]
    return people


def health(client):
    """(ok, reason). Pauses the client when bounces or complaints run high."""
    st, _ = Settings.objects.get_or_create(client=client)
    if st.paused:
        return False, st.paused_reason or "Sending is paused."
    recent = list(Send.objects.filter(client=client).exclude(sent_at=None).order_by("-sent_at").values("bounced", "complained")[:1000])
    if len(recent) >= 200:
        b = sum(1 for r in recent if r["bounced"]) / len(recent)
        c = sum(1 for r in recent if r["complained"]) / len(recent)
        if b > BOUNCE_LIMIT or c > COMPLAINT_LIMIT:
            st.paused = True
            st.paused_reason = (f"Paused automatically: {b:.1%} bounced and {c:.2%} marked as spam in the last {len(recent)} emails. "
                                "Clean the list, then unpause.")
            st.save(update_fields=["paused", "paused_reason"])
            return False, st.paused_reason
    if not st.postal_address:
        return False, "Add the business's postal address (Email → Setup). Every marketing email must show one."
    return True, ""


def context(person, client):
    first = (person.name or "").split(" ")[0]
    main = client.main
    return {"first_name": first, "name": person.name, "business": client.name, "website": main.url if main else ""}


def send_one(sub, design, domain, base_url, campaign=None, step=None):
    """Send one email, once. Returns the Send, or None if it was already sent (or isn't allowed)."""
    person, client = sub.person, sub.client
    if sub.status != Subscription.SUBSCRIBED or not person.email_hash or domain is None or domain.status != domain.VERIFIED:
        return None
    try:
        with transaction.atomic():
            row = Send.objects.create(client=client, person=person, campaign=campaign, step=step)
    except IntegrityError:
        return None  # already sent to this person
    st = Settings.objects.get(client=client)
    unsub = base_url + reverse("unsub:page", args=[unsubscribe_token(sub)])
    subject, html, text = render.render(design, context(person, client), client.name, st.postal_address, unsub)
    try:
        row.message_id = ses.send(f"{domain.from_name or client.name} <{domain.from_address}>", person.email, subject, html, text,
                                  unsub, reply_to=domain.reply_to, tags={"client": client.id, "send": row.id})
        row.sent_at = timezone.now()
    except Exception as exc:
        row.error = str(exc)[:300]
        log.warning("send %s failed: %s", row.id, exc)
    row.save(update_fields=["message_id", "sent_at", "error"])
    return row


def send_campaign(campaign, base_url):
    """Send to everyone in the audience who hasn't had it. Safe to resume after a stop or a crash."""
    ok, why = health(campaign.client)
    if not ok:
        campaign.status = Campaign.STOPPED
        campaign.save(update_fields=["status"])
        return 0, why
    campaign.status = Campaign.SENDING
    campaign.save(update_fields=["status"])
    n = 0
    for sub in audience(campaign):
        campaign.refresh_from_db(fields=["status"])
        if campaign.status == Campaign.STOPPED:
            return n, "Stopped."
        if send_one(sub, campaign.design, campaign.domain, base_url, campaign=campaign):
            n += 1
        if n and n % 200 == 0 and not health(campaign.client)[0]:
            campaign.status = Campaign.STOPPED
            campaign.save(update_fields=["status"])
            return n, health(campaign.client)[1]
    campaign.status, campaign.sent_at = Campaign.SENT, timezone.now()
    campaign.save(update_fields=["status", "sent_at"])
    return n, ""


def subscribe(person, source, tags=None, at=None):
    """Record someone's yes. Never re-subscribes someone who unsubscribed, bounced or complained."""
    sub, made = Subscription.objects.get_or_create(client=person.client, person=person, defaults={
        "source": source[:80], "consented_at": at or timezone.now(), "tags": list(tags or [])})
    if not made and tags:
        new = [t for t in tags if t not in (sub.tags or [])]
        if new:
            sub.tags = (sub.tags or []) + new
            sub.save(update_fields=["tags"])
    return sub, made
