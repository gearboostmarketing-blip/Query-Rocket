"""Data Rocket's hub: every area's daily numbers, rolled up into one table (Metric) per client.

Each area registers a collector: a function (client, day) -> [(source, metric, dim, value)]. The nightly job calls
them all for yesterday (and can backfill). Collectors read their own area's data; nothing here knows the details.

    from data import metrics
    @metrics.collector
    def social(client, day): return [("social", "reach", "facebook", 1200)]
"""
import logging
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone

from .models import Metric

log = logging.getLogger(__name__)
COLLECTORS = []

# Plain names for the dashboard. (source, metric) -> label
LABELS = {
    ("seo", "clicks"): "Google search clicks", ("seo", "impressions"): "Google search impressions",
    ("seo", "organic_sessions"): "Organic visits (GA4)", ("seo", "key_events"): "Organic conversions (GA4)",
    ("web", "visitors"): "Website visitors", ("web", "visits"): "Website visits", ("web", "actions"): "Calls, forms and orders on the site",
    ("web", "sales_cents"): "Online sales",
    ("crm", "leads"): "New leads", ("crm", "won"): "Jobs won", ("crm", "won_value_cents"): "Won value",
    ("crm", "response_minutes"): "Typical reply time (minutes)",
    ("calls", "calls"): "Calls", ("calls", "missed"): "Missed calls", ("calls", "first_time"): "First-time callers",
    ("aieo", "score"): "AIEO score", ("aieo", "mention_rate"): "Named in AI answers (%)",
}
MONEY = {"sales_cents", "won_value_cents"}
AVERAGED = {"response_minutes", "score", "mention_rate", "cite_rate"}  # don't add these up across days


def collector(fn):
    COLLECTORS.append(fn)
    return fn


def _bounds(day):
    start = timezone.make_aware(datetime.combine(day, time.min))
    return start, start + timedelta(days=1)


def rollup(client, day):
    """Recompute one client's numbers for one day. Safe to run again: it replaces that day's rows."""
    rows = {}
    for fn in COLLECTORS:
        try:
            for source, metric, dim, value in fn(client, day) or []:
                if value is None:
                    continue
                rows[(source, metric, dim or "")] = float(value)
        except Exception:
            log.exception("metrics collector %s failed for %s %s", fn.__name__, client, day)
    with transaction.atomic():
        sources = {k[0] for k in rows} | {getattr(fn, "source", "") for fn in COLLECTORS}
        Metric.objects.filter(client=client, date=day, source__in=[s for s in sources if s]).delete()
        Metric.objects.bulk_create([Metric(client=client, date=day, source=s, metric=m, dim=d, value=v)
                                    for (s, m, d), v in rows.items() if v != 0 or (s, m) in LABELS])
    return len(rows)


def series(client, source, metric, start, end, dim=""):
    """{date: value} for a metric between two dates (inclusive)."""
    qs = Metric.objects.filter(client=client, source=source, metric=metric, dim=dim, date__gte=start, date__lte=end)
    return {m.date: m.value for m in qs}


def total(client, source, metric, start, end, dim=""):
    vals = list(series(client, source, metric, start, end, dim).values())
    if not vals:
        return None
    if metric in AVERAGED:
        return sum(vals) / len(vals)
    return sum(vals)


def by_dim(client, source, metric, start, end):
    """{dim: total} for a metric's breakdown (channels, platforms)."""
    out = {}
    for m in Metric.objects.filter(client=client, source=source, metric=metric, date__gte=start, date__lte=end).exclude(dim=""):
        out[m.dim] = out.get(m.dim, 0) + m.value
    return out


# ------------------------------------------------------------------ collectors for what exists today

@collector
def seo(client, day):
    from core.models import AnalyticsDaily, PageDaily
    sites = list(client.sites.values_list("id", flat=True))
    g = PageDaily.objects.filter(site__in=sites, date=day).aggregate(c=Sum("clicks"), i=Sum("impressions"))
    a = AnalyticsDaily.objects.filter(site__in=sites, date=day).aggregate(s=Sum("sessions"), k=Sum("key_events"))
    return [("seo", "clicks", "", g["c"] or 0), ("seo", "impressions", "", g["i"] or 0),
            ("seo", "organic_sessions", "", a["s"] or 0), ("seo", "key_events", "", a["k"] or 0)]
seo.source = "seo"


@collector
def web(client, day):
    from .models import Event
    start, end = _bounds(day)
    ev = Event.objects.filter(client=client, ts__gte=start, ts__lt=end)
    views = ev.filter(kind=Event.PAGEVIEW)
    out = [("web", "visitors", "", views.values("visitor").distinct().count()),
           ("web", "visits", "", views.exclude(session="").values("session").distinct().count()),
           ("web", "actions", "", ev.filter(kind__in=Event.CONVERSIONS).count()),
           ("web", "sales_cents", "", ev.filter(kind=Event.ORDER).aggregate(v=Sum("value_cents"))["v"] or 0)]
    for r in views.exclude(medium="").values("medium").annotate(n=Count("session", distinct=True)):
        out.append(("web", "visits", r["medium"], r["n"]))
    for r in ev.filter(kind__in=Event.CONVERSIONS).exclude(visitor=None).values("visitor__first_medium").annotate(n=Count("id")):
        out.append(("web", "actions", r["visitor__first_medium"] or "unknown", r["n"]))
    return out
web.source = "web"


@collector
def crm(client, day):
    try:
        from crm.models import Lead
    except ImportError:
        return []
    start, end = _bounds(day)
    new = Lead.objects.filter(client=client, created_at__gte=start, created_at__lt=end)
    won = Lead.objects.filter(client=client, stage=Lead.WON, closed_at__gte=start, closed_at__lt=end)
    out = [("crm", "leads", "", new.count()), ("crm", "won", "", won.count()),
           ("crm", "won_value_cents", "", won.aggregate(v=Sum("value_cents"))["v"] or 0)]
    times = sorted(x.response_minutes for x in new.exclude(first_response_at=None))
    if times:
        out.append(("crm", "response_minutes", "", times[len(times) // 2]))
    for r in new.values("medium").annotate(n=Count("id")):
        out.append(("crm", "leads", r["medium"] or "unknown", r["n"]))
    for r in won.values("medium").annotate(n=Count("id"), v=Sum("value_cents")):
        out.append(("crm", "won", r["medium"] or "unknown", r["n"]))
        out.append(("crm", "won_value_cents", r["medium"] or "unknown", r["v"] or 0))
    return out
crm.source = "crm"


@collector
def calls(client, day):
    try:
        from crm.models import Call
    except ImportError:
        return []
    start, end = _bounds(day)
    c = Call.objects.filter(client=client, started_at__gte=start, started_at__lt=end)
    out = [("calls", "calls", "", c.count()), ("calls", "missed", "", c.filter(status__in=("missed", "busy", "failed")).count()),
           ("calls", "first_time", "", c.filter(first_time=True).count())]
    for r in c.exclude(tracking=None).values("tracking__source").annotate(n=Count("id")):
        out.append(("calls", "calls", r["tracking__source"], r["n"]))
    return out
calls.source = "calls"


@collector
def aieo(client, day):
    from core.models import AIScan
    main = client.main
    if not main:
        return []
    start, end = _bounds(day)
    scan = AIScan.objects.filter(site=main, status=AIScan.DONE, finished_at__gte=start, finished_at__lt=end).order_by("-finished_at").first()
    if not scan:
        return []
    try:
        from aieo.score import score
    except ImportError:
        return []
    s = score(scan)
    return [("aieo", "score", "", s["score"]), ("aieo", "mention_rate", "", s["mention_rate"]), ("aieo", "cite_rate", "", s["cite_rate"])] if s else []
aieo.source = "aieo"


def rollup_all(day=None, days=1):
    from core.models import Client
    day = day or (timezone.localdate() - timedelta(days=1))
    n = 0
    for client in Client.objects.all():
        for i in range(days):
            n += rollup(client, day - timedelta(days=i))
    return n
