"""The monthly marketing report a client receives: every source in one place, in plain words.

Built from the Data hub (data.Metric) and the other apps, frozen when made so the numbers don't shift after it's sent.
Drafts are made on a schedule; a person reviews, adds a note and sends."""
import calendar
import secrets
from datetime import date, timedelta

from django.utils import timezone

from . import metrics
from .models import Report, ReportSettings

SECTIONS = [
    ("numbers", "Headline numbers"),
    ("channels", "Where results came from"),
    ("search", "Google search"),
    ("profile", "Google Business Profile and reviews"),
    ("leads", "Leads and calls"),
    ("email", "Email"),
    ("social", "Social posts"),
    ("work", "Work done this month"),
    ("next", "Coming up next month"),
]
DEFAULT_SECTIONS = ["numbers", "channels", "search", "profile", "leads", "work", "next"]
DEFAULT_NUMBERS = ["web:visitors", "web:actions", "crm:leads", "calls:calls", "seo:clicks", "local:views", "crm:won_value_cents", "local:reviews"]
CHANNELS = [("organic", "Search"), ("ai", "AI answers"), ("cpc", "Paid search"), ("social", "Social"), ("email", "Email"),
            ("referral", "Other sites"), ("direct", "Direct"), ("gbp", "Google Business Profile"), ("print", "Print and signs")]


def settings_for(client):
    s, made = ReportSettings.objects.get_or_create(client=client)
    if made or not s.sections:
        s.sections, s.numbers = list(DEFAULT_SECTIONS), list(DEFAULT_NUMBERS)
        s.save(update_fields=["sections", "numbers"])
    return s


def available_numbers(client):
    """Every (source, metric) the hub has for this client, with its label."""
    from .models import Metric
    have = set(Metric.objects.filter(client=client, dim="").values_list("source", "metric").distinct())
    return [(f"{s}:{m}", metrics.LABELS.get((s, m), f"{s} {m}")) for s, m in sorted(have, key=lambda x: metrics.LABELS.get(x, ""))]


def _bounds(month):
    end = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    prev = (month - timedelta(days=1)).replace(day=1)
    return month, end, prev, month - timedelta(days=1)


def _num(client, key, a, b, pa, pb):
    source, metric = key.split(":", 1)
    now, before = metrics.total(client, source, metric, a, b), metrics.total(client, source, metric, pa, pb)
    if now is None and before is None:
        return None
    change = round(100 * ((now or 0) - before) / before) if before else None
    return {"key": key, "label": metrics.LABELS.get((source, metric), metric), "now": now or 0, "before": before or 0,
            "change": change, "money": metric in metrics.MONEY, "avg": metric in metrics.AVERAGED}


def build(client, month):
    s = settings_for(client)
    a, b, pa, pb = _bounds(month)
    out = {"client": client.name, "agency": client.agency.name if client.agency else "", "month": month.isoformat(),
           "sections": [k for k in s.sections if k in dict(SECTIONS)], "made": timezone.localdate().isoformat()}
    out["numbers"] = [n for n in (_num(client, k, a, b, pa, pb) for k in s.numbers) if n]
    visits = metrics.by_dim(client, "web", "visits", a, b)
    leads_ = metrics.by_dim(client, "crm", "leads", a, b)
    calls_ = metrics.by_dim(client, "calls", "calls", a, b)
    won = metrics.by_dim(client, "crm", "won_value_cents", a, b)
    rows = []
    for key, label in CHANNELS:
        r = {"label": label, "visits": visits.get(key, 0), "leads": leads_.get(key, 0), "calls": calls_.get(key, 0), "won": won.get(key, 0)}
        if any(v for k, v in r.items() if k != "label"):
            rows.append(r)
    rows.sort(key=lambda r: (-r["won"], -r["leads"], -r["visits"]))
    out["channels"] = rows
    out["search"] = [n for n in (_num(client, k, a, b, pa, pb) for k in ("seo:clicks", "seo:impressions", "aieo:score")) if n]
    out["profile"] = [n for n in (_num(client, k, a, b, pa, pb) for k in ("local:views", "local:calls", "local:directions", "local:website", "local:reviews")) if n]
    try:
        from localrocket.models import GbpLink
        link = GbpLink.objects.filter(client=client).first()
        if link and link.rating:
            out["rating"] = {"rating": float(link.rating), "total": link.review_count}
    except ImportError:
        pass
    out["leads"] = [n for n in (_num(client, k, a, b, pa, pb) for k in ("crm:leads", "crm:won", "crm:won_value_cents", "calls:calls", "calls:missed", "crm:response_minutes")) if n]
    out["email"] = [n for n in (_num(client, k, a, b, pa, pb) for k in ("email:sent", "email:opened", "email:clicked", "email:subscribers_new")) if n]
    out["social"] = [n for n in (_num(client, k, a, b, pa, pb) for k in ("social:posts",)) if n]
    # Work done and next month come from the checklists and calendars (Success Rocket's client update does the same).
    try:
        from success import snapshot
        snap = snapshot.build(client, month, today=b)
        out["work"] = snap.get("done", [])
        out["plan"] = snap.get("plan", [])
    except Exception:
        out["work"], out["plan"] = [], []
    try:
        from content.models import Item
        nxt = (b + timedelta(days=1))
        nend = nxt.replace(day=calendar.monthrange(nxt.year, nxt.month)[1])
        out["next"] = [{"title": i.title or i.get_kind_display(), "kind": i.get_kind_display(), "due": i.due.isoformat()}
                       for i in Item.objects.filter(client=client, due__gte=nxt, due__lte=nend).order_by("due")[:12]]
    except ImportError:
        out["next"] = []
    return out


def make(client, month, rebuild=False):
    r = Report.objects.filter(client=client, month=month).first()
    if r and (r.status == Report.SENT or not rebuild):
        return r
    data = build(client, month)
    if r:
        r.data = data
        r.save(update_fields=["data"])
        return r
    return Report.objects.create(client=client, month=month, data=data, token=secrets.token_urlsafe(24))


def last_month(today=None):
    today = today or timezone.localdate()
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def due_drafts(today=None):
    """Make last month's draft for every client whose draft day is today. Returns the drafts made."""
    from core import areas
    from core.models import Client
    today = today or timezone.localdate()
    made = []
    live = areas.live_keys()
    for c in Client.objects.exclude(main_site=None):
        if "data" not in areas.client_keys(c, live):
            continue
        s = settings_for(c)
        if s.draft_day and s.draft_day == today.day and not Report.objects.filter(client=c, month=last_month(today)).exists():
            made.append(make(c, last_month(today)))
    return made


def recipients(client):
    s = settings_for(client)
    return [e.strip() for e in (s.recipients or "").replace(";", ",").split(",") if "@" in e]


def send(rep, user, base_url):
    """Email the report to the client. Only ever called by a person pressing Send."""
    from django.core.mail import EmailMultiAlternatives
    from django.template.loader import render_to_string

    from core import conf
    to = recipients(rep.client)
    if not to:
        raise ValueError("Add who gets the report under Report settings first.")
    if rep.status == Report.SENT:
        raise ValueError("This report has already been sent.")
    month = rep.month.strftime("%B %Y")
    ctx = {"r": rep, "d": rep.data, "month": rep.month, "link": f"{base_url.rstrip('/')}/r/{rep.token}/", "note": rep.note}
    html = render_to_string("data/report_email.html", ctx)
    text = render_to_string("data/report_email.txt", ctx)
    reply = conf.get("REPORT_EMAIL_TO") or []
    msg = EmailMultiAlternatives(f"Your {month} marketing report", text, conf.get("DEFAULT_FROM_EMAIL"), to,
                                 reply_to=reply[:1] or None, bcc=reply[:1] or None, connection=conf.mail_connection())
    msg.attach_alternative(html, "text/html")
    msg.send()
    rep.status, rep.sent_at, rep.sent_to = Report.SENT, timezone.now(), ", ".join(to)[:1000]
    rep.sent_by = (user.get_full_name() or user.username)[:150]
    rep.save(update_fields=["status", "sent_at", "sent_to", "sent_by"])
    return to
