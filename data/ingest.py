"""Turns a batch of events from a client's website into Visitors, People and Events.

The WordPress plugin receives events from the visitor's browser on the client's own domain (first-party), then
forwards them here signed with the site's connector secret. Nothing is trusted from the browser beyond its own
visit: amounts and identities from orders come from the plugin's server-side hooks (`server: true`).
"""
import hashlib
import hmac
import re
from datetime import datetime, timedelta, timezone as dt_tz

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.crypto import encrypt

from . import sources
from .models import Event, Person, Visitor

MAX_EVENTS = 50
MAX_BODY = 64 * 1024
KINDS = {k for k, _ in Event.KINDS}
VID_RE = re.compile(r"^[A-Za-z0-9_-]{8,48}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,24}$", re.I)


def _keyed(value):
    return hmac.new(settings.SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest() if value else ""


def norm_email(v):
    v = (v or "").strip().lower()[:254]
    return v if EMAIL_RE.match(v) else ""


def norm_phone(v):
    digits = re.sub(r"\D", "", v or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if 7 <= len(digits) <= 15 else ""


def email_hash(v):
    return _keyed("e:" + norm_email(v)) if norm_email(v) else ""


def phone_hash(v):
    return _keyed("p:" + norm_phone(v)) if norm_phone(v) else ""


def _ts(raw, now):
    """Event time from the browser, trusted only within a sane window (clocks drift; batches are sent late)."""
    try:
        t = datetime.fromtimestamp(float(raw) / 1000, tz=dt_tz.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return now
    return t if now - timedelta(hours=24) <= t <= now + timedelta(minutes=5) else now


def _s(v, n):
    return str(v or "")[:n]


def _path(url):
    from urllib.parse import urlparse
    try:
        p = urlparse(url or "")
    except ValueError:
        return ""
    return (p.path or "/")[:500]


def find_or_create_person(client, email="", phone="", name="", how="form", now=None, touch=None):
    """The person with this email (or phone) for this client, created if new; details filled in, never erased."""
    now = now or timezone.now()
    eh, ph = email_hash(email), phone_hash(phone)
    if not eh and not ph:
        return None
    person = None
    if eh:
        person = Person.objects.filter(client=client, email_hash=eh).first()
    if not person and ph:
        person = Person.objects.filter(client=client, phone_hash=ph).first()
    if person is None:
        touch = touch or {}
        try:
            with transaction.atomic():
                person = Person.objects.create(
                    client=client, email_enc=encrypt(norm_email(email)) if eh else "", email_hash=eh,
                    phone_enc=encrypt(norm_phone(phone)) if ph else "", phone_hash=ph, name=_s(name, 200).strip(),
                    first_seen=touch.get("first_seen") or now, last_seen=now, how_known=how,
                    first_source=touch.get("first_source", ""), first_medium=touch.get("first_medium", ""),
                    first_campaign=touch.get("first_campaign", ""), first_landing=touch.get("first_landing", ""))
            return person
        except IntegrityError:
            person = Person.objects.get(client=client, email_hash=eh)
    changed = []
    if eh and not person.email_hash:
        person.email_enc, person.email_hash = encrypt(norm_email(email)), eh
        changed += ["email_enc", "email_hash"]
    if ph and not person.phone_hash:
        person.phone_enc, person.phone_hash = encrypt(norm_phone(phone)), ph
        changed += ["phone_enc", "phone_hash"]
    if name and not person.name:
        person.name = _s(name, 200).strip()
        changed.append("name")
    if now > person.last_seen:
        person.last_seen = now
        changed.append("last_seen")
    if changed:
        person.save(update_fields=changed)
    return person


def link_visitor(visitor, person):
    """Join a visitor (and all its past events) to a person. The person's first touch is the earliest visit's."""
    if not visitor or not person or visitor.person_id == person.id:
        return
    visitor.person = person
    visitor.save(update_fields=["person"])
    Event.objects.filter(visitor=visitor, person__isnull=True).update(person=person)
    if visitor.first_seen < person.first_seen:
        person.first_seen = visitor.first_seen
        person.first_source, person.first_medium = visitor.first_source, visitor.first_medium
        person.first_campaign, person.first_landing = visitor.first_campaign, visitor.first_landing
        person.save(update_fields=["first_seen", "first_source", "first_medium", "first_campaign", "first_landing"])
    if visitor.gpc and not person.do_not_sell:
        person.do_not_sell = True
        person.save(update_fields=["do_not_sell"])


def ingest(site, payload):
    """Store a batch. Returns the number of events kept. Bad items are skipped, never fatal."""
    client = site.client
    if client is None:
        return 0
    now = timezone.now()
    ua = _s(payload.get("ua"), 400)
    server = bool(payload.get("server"))
    if not server and sources.is_bot(ua):
        return 0
    items = payload.get("events") or []
    if not isinstance(items, list):
        return 0
    own_hosts = [s.domain for s in client.sites.all()]
    kept = 0
    visitors = {}
    for raw in items[:MAX_EVENTS]:
        if not isinstance(raw, dict):
            continue
        kind = raw.get("k")
        if kind not in KINDS or (kind == Event.ORDER and not server):
            continue  # orders only count when WooCommerce itself reports them
        vid = _s(raw.get("v"), 48)
        if vid and not VID_RE.match(vid):
            vid = ""
        ts = _ts(raw.get("t"), now)
        url = _s(raw.get("u"), 2000)
        src, med, camp, term = sources.classify(url, _s(raw.get("r"), 2000), own_hosts) if kind == Event.PAGEVIEW else ("", "", "", "")

        visitor = None
        if vid:
            visitor = visitors.get(vid)
            if visitor is None:
                visitor, made = Visitor.objects.get_or_create(client=client, vid=vid, defaults={
                    "first_site": site, "first_seen": ts, "last_seen": ts, "first_source": src, "first_medium": med,
                    "first_campaign": camp, "first_landing": _path(url), "device": sources.device(ua),
                    "gpc": bool(raw.get("gpc")), "anonymous": vid.startswith("a_")})
                visitors[vid] = visitor
            if ts > visitor.last_seen:
                visitor.last_seen = ts
            if raw.get("gpc") and not visitor.gpc:
                visitor.gpc = True
            if not visitor.first_source and src:  # first visit with a known source wins
                visitor.first_source, visitor.first_medium, visitor.first_campaign = src, med, camp

        person = visitor.person if visitor and visitor.person_id else None
        who = raw.get("id") if isinstance(raw.get("id"), dict) else {}
        if who and (kind in (Event.FORM, Event.IDENTIFY, Event.ORDER)) and not (visitor and visitor.anonymous):
            touch = {"first_seen": visitor.first_seen, "first_source": visitor.first_source, "first_medium": visitor.first_medium,
                     "first_campaign": visitor.first_campaign, "first_landing": visitor.first_landing} if visitor else None
            found = find_or_create_person(client, who.get("email"), who.get("phone"), who.get("name"),
                                          how="order" if kind == Event.ORDER else "form", now=ts, touch=touch)
            if found:
                person = found
                link_visitor(visitor, person)
        if person and ts > person.last_seen:
            person.last_seen = ts
            person.save(update_fields=["last_seen"])

        props = raw.get("p") if isinstance(raw.get("p"), dict) else {}
        props = {str(k)[:40]: _s(v, 200) for k, v in list(props.items())[:10]}
        value = 0
        if kind == Event.ORDER and props.get("order") and Event.objects.filter(
                site=site, kind=Event.ORDER, props__order=props["order"]).exists():
            continue  # WooCommerce can report one order more than once
        if kind == Event.ORDER:
            try:
                value = max(0, min(10_000_000, round(float(raw.get("val") or 0) * 100)))
            except (TypeError, ValueError):
                value = 0
        event = Event.objects.create(client=client, site=site, visitor=visitor, person=person, ts=ts, kind=kind,
                                     session=_s(raw.get("s"), 24), path=_path(url) if url else _s(raw.get("path"), 500),
                                     title=_s(raw.get("ti"), 300), source=src, medium=med, campaign=camp, term=term,
                                     value_cents=value, props=props)
        kept += 1
        if person and kind in (Event.FORM, Event.ORDER):
            from .signals import person_activity
            person_activity.send(sender=Event, person=person, event=event, message=_s(who.get("message"), 1000).strip())
    for v in visitors.values():
        v.save(update_fields=["last_seen", "gpc", "first_source", "first_medium", "first_campaign"])
    return kept


def forget(person):
    """Erase a person: their details, their events, and the link from their visitors (privacy request)."""
    Event.objects.filter(person=person).delete()
    Visitor.objects.filter(person=person).delete()
    person.delete()
