"""Who gets an email, sending it once, and the rules that keep every client's sending healthy.

Guarantees:
- Nobody gets the same campaign or automation email twice (a unique row is claimed before sending; if a worker
  dies mid-send the row is left alone rather than risk a duplicate).
- Unsubscribed, bounced and complained addresses are never emailed.
- Temporary errors (Amazon throttling, a network blip) are retried up to 3 times; permanent ones aren't.
- A campaign whose worker stopped is picked up again and finishes where it left off.
- A client whose bounces or spam complaints run high is paused before it hurts anyone else.
"""
import hashlib
import logging
import time
from datetime import timedelta

from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from data.models import Event

from . import render, ses
from .models import Campaign, Send, Settings, Subscription

log = logging.getLogger(__name__)
SALT = "qr-unsubscribe"
BOUNCE_LIMIT = 0.05      # 5% of the last 1,000 sends bounced: pause
COMPLAINT_LIMIT = 0.001  # 0.1% marked as spam: pause (Gmail and Yahoo's line is 0.3%)
MAX_ATTEMPTS = 3
TRANSIENT = ("Throttl", "TooManyRequests", "ServiceUnavailable", "InternalFailure", "RequestTimeout", "EndpointConnectionError",
             "ConnectionError", "ReadTimeout", "ConnectTimeout", "LimitExceeded", "SlowDown")

RULES = [  # (field, label, kind of value)
    ("tag", "Has the tag", "text"),
    ("no_tag", "Doesn't have the tag", "text"),
    ("source", "Signed up from (form name contains)", "text"),
    ("customer", "Is a customer", "yesno"),
    ("opened_within", "Opened an email in the last … days", "days"),
    ("not_opened_within", "Hasn't opened an email in the last … days", "days"),
    ("subscribed_within", "Subscribed in the last … days", "days"),
    ("subscribed_before", "Subscribed more than … days ago", "days"),
    ("clicked_campaign", "Clicked the campaign", "campaign"),
    ("not_opened_campaign", "Didn't open the campaign", "campaign"),
]


def unsubscribe_token(sub):
    return signing.dumps({"s": sub.id}, salt=SALT)


def read_token(token):
    try:
        return signing.loads(token, salt=SALT, max_age=60 * 60 * 24 * 400).get("s")
    except signing.BadSignature:
        return None


def clean_rules(raw):
    fields = {f: k for f, _, k in RULES}
    out = []
    for r in (raw or [])[:10]:
        if not isinstance(r, dict) or r.get("field") not in fields:
            continue
        v = str(r.get("value", "")).strip()[:80]
        if fields[r["field"]] == "days":
            try:
                v = max(1, min(3650, int(v)))
            except ValueError:
                continue
        elif fields[r["field"]] == "campaign":
            try:
                v = int(v)
            except ValueError:
                continue
        elif fields[r["field"]] == "yesno":
            v = "yes" if v in ("yes", "1", "true") else "no"
        elif not v:
            continue
        out.append({"field": r["field"], "value": v})
    return out


def _customers(client):
    try:
        from crm.models import Lead
        won = set(Lead.objects.filter(client=client, stage=Lead.WON).values_list("person_id", flat=True))
    except ImportError:
        won = set()
    return won | set(Event.objects.filter(client=client, kind=Event.ORDER).exclude(person=None).values_list("person_id", flat=True))


def _active_since(client, days):
    since = timezone.now() - timedelta(days=days)
    return set(Send.objects.filter(client=client).filter(Q(opened_at__gte=since) | Q(clicked_at__gte=since)).values_list("person_id", flat=True))


def _match(sub, rule, cache, client):
    f, v = rule["field"], rule["value"]
    now = timezone.now()
    if f == "tag":
        return v.lower() in [t.lower() for t in sub.tags or []]
    if f == "no_tag":
        return v.lower() not in [t.lower() for t in sub.tags or []]
    if f == "source":
        return v.lower() in (sub.source or "").lower()
    if f == "customer":
        if "customers" not in cache:
            cache["customers"] = _customers(client)
        return (sub.person_id in cache["customers"]) == (v == "yes")
    if f in ("opened_within", "not_opened_within"):
        k = f"active{v}"
        if k not in cache:
            cache[k] = _active_since(client, v)
        return (sub.person_id in cache[k]) == (f == "opened_within")
    if f == "subscribed_within":
        return sub.consented_at >= now - timedelta(days=v)
    if f == "subscribed_before":
        return sub.consented_at < now - timedelta(days=v)
    if f in ("clicked_campaign", "not_opened_campaign"):
        k = f"{f}{v}"
        if k not in cache:
            qs = Send.objects.filter(campaign_id=v, client=client)
            cache[k] = set((qs.exclude(clicked_at=None) if f == "clicked_campaign" else qs.exclude(opened_at=None)).values_list("person_id", flat=True))
        return (sub.person_id in cache[k]) == (f == "clicked_campaign")
    return True


def audience(campaign):
    """Subscribed people for a campaign. Unsubscribed, bounced and complained are never included."""
    subs = Subscription.objects.filter(client=campaign.client, status=Subscription.SUBSCRIBED).select_related("person").order_by("id")
    people = [s for s in subs if s.person.email_hash]
    a = campaign.audience
    if a in ("customers", "leads"):
        won = _customers(campaign.client)
        people = [s for s in people if (s.person_id in won) == (a == "customers")]
    elif a == "engaged":
        active = _active_since(campaign.client, 90)
        people = [s for s in people if s.person_id in active]
    elif a == "quiet":
        cutoff = timezone.now() - timedelta(days=90)
        people = [s for s in people if s.person.last_seen < cutoff]
    elif a == "tag":
        people = [s for s in people if campaign.tag and campaign.tag.lower() in [t.lower() for t in s.tags or []]]
    elif a == "custom":
        rules, cache = clean_rules(campaign.rules), {}
        people = [s for s in people if all(_match(s, r, cache, campaign.client) for r in rules)] if rules else []
    if campaign.resend_of_id:
        opened = set(Send.objects.filter(campaign_id=campaign.resend_of_id).exclude(opened_at=None).values_list("person_id", flat=True))
        people = [s for s in people if s.person_id not in opened]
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
    name = (person.name or "").strip()
    first, _, last = name.partition(" ")
    main = client.main
    return {"first_name": first, "last_name": last, "name": name, "email": person.email or "", "business": client.name,
            "website": main.url if main else ""}


def _transient(exc):
    text = f"{exc.__class__.__name__} {exc}"
    return any(t in text for t in TRANSIENT)


def _pace():
    """Stay under Amazon's per-second sending rate (SES_RATE, default 10 a second)."""
    from django.conf import settings
    try:
        rate = float(getattr(settings, "SES_RATE", 10))
    except (TypeError, ValueError):
        rate = 10
    if rate > 0:
        time.sleep(1 / rate)


def send_one(sub, design, domain, base_url, campaign=None, step=None, subject=None, variant="", compiled=None):
    """Send one email, once. Returns the Send when it went out now, else None."""
    person, client = sub.person, sub.client
    if sub.status != Subscription.SUBSCRIBED or not person.email_hash or domain is None or domain.status != domain.VERIFIED:
        return None
    key = {"campaign": campaign} if campaign else {"step": step}
    try:
        with transaction.atomic():
            row, made = Send.objects.get_or_create(client=client, person=person, **key, defaults={"variant": variant})
    except IntegrityError:
        return None
    if row.sent_at:
        return None
    if not made and (not row.error or row.attempts >= MAX_ATTEMPTS):
        return None  # in flight elsewhere, or a worker died mid-send: never risk sending twice
    st = Settings.objects.get(client=client)
    compiled = compiled or render.compile_design(design, client.name, st.postal_address)
    if subject is not None:
        compiled = (subject,) + tuple(compiled[1:])
    unsub = base_url + reverse("unsub:page", args=[unsubscribe_token(sub)])
    subj, html, text = render.personalize(compiled, context(person, client), unsub)
    row.attempts += 1
    row.save(update_fields=["attempts"])
    try:
        row.message_id = ses.send(f"{domain.from_name or client.name} <{domain.from_address}>", person.email, subj, html, text,
                                  unsub, reply_to=domain.reply_to, tags={"client": client.id, "send": row.id})
        row.sent_at, row.error = timezone.now(), ""
    except Exception as exc:
        row.error = str(exc)[:300]
        if not _transient(exc):
            row.attempts = MAX_ATTEMPTS
        log.warning("send %s failed (attempt %s): %s", row.id, row.attempts, exc)
    row.save(update_fields=["message_id", "sent_at", "error", "attempts"])
    return row if row.sent_at else None


def _bucket(campaign, sub):
    return int(hashlib.sha256(f"{campaign.id}:{sub.id}".encode()).hexdigest()[:8], 16) % 1000


def _beat(campaign):
    Campaign.objects.filter(id=campaign.id).update(heartbeat_at=timezone.now())


def _stopped(campaign):
    campaign.refresh_from_db(fields=["status"])
    return campaign.status == Campaign.STOPPED


def ab_result(campaign):
    """{variant: (sent, opened, clicked)} for an A/B test."""
    out = {}
    for v in ("a", "b"):
        qs = Send.objects.filter(campaign=campaign, variant=v).exclude(sent_at=None)
        out[v] = (qs.count(), qs.exclude(opened_at=None).count(), qs.exclude(clicked_at=None).count())
    return out


def decide_winner(campaign):
    r = ab_result(campaign)
    idx = 2 if campaign.ab_metric == "clicks" else 1
    rate = {v: (r[v][idx] / r[v][0]) if r[v][0] else 0 for v in r}
    return "b" if rate["b"] > rate["a"] else "a"


def send_campaign(campaign, base_url):
    """Send to everyone in the audience who hasn't had it. Safe to run again after a stop, a crash or an A/B pause."""
    ok, why = health(campaign.client)
    if not ok:
        campaign.status = Campaign.STOPPED
        campaign.save(update_fields=["status"])
        return 0, why
    campaign.status, campaign.heartbeat_at = Campaign.SENDING, timezone.now()
    campaign.save(update_fields=["status", "heartbeat_at"])
    st = Settings.objects.get(client=campaign.client)
    compiled = render.compile_design(campaign.design, campaign.client.name, st.postal_address)
    people = audience(campaign)
    n = 0
    testing = campaign.ab_pct and campaign.subject_b.strip() and not campaign.ab_winner
    if testing and not campaign.ab_test_sent_at:
        cut = campaign.ab_pct * 10  # per mille
        group = [s for s in people if _bucket(campaign, s) < cut]
        for i, sub in enumerate(group):
            if i % 25 == 0 and _stopped(campaign):
                return n, "Stopped."
            v = "a" if _bucket(campaign, sub) % 2 == 0 else "b"
            if send_one(sub, campaign.design, campaign.domain, base_url, campaign=campaign, variant=v, compiled=compiled,
                        subject=campaign.subject_b if v == "b" else None):
                n += 1
                _pace()
            if n and n % 50 == 0:
                _beat(campaign)
        campaign.ab_test_sent_at = timezone.now()
        campaign.save(update_fields=["ab_test_sent_at"])
        return n, "testing"
    if testing:
        if campaign.ab_test_sent_at + timedelta(hours=campaign.ab_hours) > timezone.now():
            return 0, "testing"
        campaign.ab_winner = decide_winner(campaign)
        campaign.save(update_fields=["ab_winner"])
    winner_subject = campaign.subject_b if campaign.ab_winner == "b" else None
    for i, sub in enumerate(people):
        if i % 25 == 0 and _stopped(campaign):
            return n, "Stopped."
        if send_one(sub, campaign.design, campaign.domain, base_url, campaign=campaign, compiled=compiled,
                    subject=winner_subject, variant=campaign.ab_winner or ""):
            n += 1
            _pace()
        if n and n % 50 == 0:
            _beat(campaign)
            if n % 200 == 0 and not health(campaign.client)[0]:
                campaign.status = Campaign.STOPPED
                campaign.save(update_fields=["status"])
                return n, health(campaign.client)[1]
    campaign.status, campaign.sent_at = Campaign.SENT, timezone.now()
    campaign.save(update_fields=["status", "sent_at"])
    return n, ""


def retry_failed(base_url):
    """Temporary failures get another go, a few minutes later, up to MAX_ATTEMPTS."""
    n = 0
    cutoff = timezone.now() - timedelta(minutes=3)
    rows = (Send.objects.filter(sent_at=None, attempts__lt=MAX_ATTEMPTS).exclude(error="")
            .exclude(campaign__status=Campaign.STOPPED).select_related("campaign__design", "campaign__domain", "step__design",
                                                                       "step__automation__domain", "client", "person")[:500])
    for row in rows:
        if row.campaign_id and row.campaign.heartbeat_at and row.campaign.heartbeat_at > cutoff and row.campaign.status == Campaign.SENDING:
            continue  # still being sent; leave it to that worker
        sub = Subscription.objects.filter(client=row.client, person=row.person).select_related("person", "client").first()
        if not sub:
            continue
        if row.campaign_id:
            c = row.campaign
            subject = c.subject_b if row.variant == "b" else None
            ok = send_one(sub, c.design, c.domain, base_url, campaign=c, subject=subject, variant=row.variant)
        else:
            ok = send_one(sub, row.step.design, row.step.automation.domain, base_url, step=row.step)
        n += bool(ok)
    return n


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
