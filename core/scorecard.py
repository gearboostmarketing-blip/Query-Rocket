"""The owner's scorecard: a short list of numbers that tell the agency's story at a glance, each with a target and a
colour (in the spirit of a CEO dashboard: few numbers, each owned, green means on target).

Every number is computed from what the app already knows. Targets are set by the owner on the page."""
import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.db.models import Q, Sum
from django.utils import timezone


@dataclass
class Kpi:
    key: str
    label: str
    group: str
    owner: str          # which workspace owns it
    better: str         # "up" or "down"
    fmt: str = "n"      # n, pct, money, min
    default: float = None
    help: str = ""
    actual: float = None
    previous: float = None
    target: float = None
    note: str = ""
    href: str = ""

    @property
    def status(self):
        if self.actual is None or self.target is None:
            return "none"
        a, t = self.actual, self.target
        if self.better == "up":
            return "good" if a >= t else "warn" if a >= 0.8 * t else "bad"
        return "good" if a <= t else "warn" if a <= max(t * 1.25, t + 1) else "bad"

    @property
    def trend(self):
        if self.actual is None or self.previous is None or self.actual == self.previous:
            return ""
        up = self.actual > self.previous
        good = up == (self.better == "up")
        return ("▲" if up else "▼") + (" good" if good else " bad")

    @property
    def show_actual(self):
        return self.show(self.actual)

    @property
    def show_target(self):
        return self.show(self.target)

    @property
    def show_previous(self):
        return self.show(self.previous) if self.previous is not None else ""

    def show(self, v):
        if v is None:
            return "—"
        if self.fmt == "pct":
            return f"{round(v)}%"
        if self.fmt == "money":
            return f"${v / 100:,.0f}"
        if self.fmt == "min":
            return f"{round(v)} min"
        return f"{round(v):,}"


KPIS = [
    Kpi("clients", "Active clients", "Growth", "Agency", "up", default=None, help="Clients with at least one site."),
    Kpi("new_clients", "New clients", "Growth", "Agency", "up", default=1),
    Kpi("billed", "Billed this month", "Growth", "Billing", "up", "money", help="Invoices for the month, wholesale and direct."),
    Kpi("collected", "Cash collected", "Growth", "Billing", "up", "money"),
    Kpi("on_pace", "Clients on pace this month", "Delivery", "Checklists", "up", "pct", 90, "Checklist progress within 20 points of where it should be today."),
    Kpi("on_time", "Planned pieces delivered on time", "Delivery", "Content and Social", "up", "pct", 95),
    Kpi("late_requests", "Client requests running late", "Delivery", "Client success", "down", default=0),
    Kpi("fixes_waiting", "SEO fixes waiting for review", "Delivery", "SEO", "down", default=20),
    Kpi("healthy", "Healthy clients", "Clients", "Client success", "up", "pct", 80),
    Kpi("at_risk", "Clients at risk", "Clients", "Client success", "down", default=0),
    Kpi("checkins", "Check-ins with clients", "Clients", "Client success", "up", default=None),
    Kpi("leads", "Leads for clients", "Client results", "CRM", "up"),
    Kpi("calls", "Calls for clients", "Client results", "CRM", "up"),
    Kpi("clicks", "Google clicks for clients", "Client results", "SEO", "up"),
    Kpi("reviews", "New Google reviews", "Client results", "Local", "up"),
    Kpi("reply", "Typical first reply to a new lead", "Client results", "CRM", "down", "min", 15),
]
GROUPS = ["Growth", "Delivery", "Clients", "Client results"]


def _bounds(period, today):
    if period == "week":
        start = today - timedelta(days=today.weekday())
        return start, today, start - timedelta(days=7), start - timedelta(days=1)
    start = today.replace(day=1)
    prev_end = start - timedelta(days=1)
    return start, today, prev_end.replace(day=1), prev_end


def _aware(d, end=False):
    return timezone.make_aware(datetime.combine(d, time.max if end else time.min))


def build(period="week", today=None, targets=None):
    from core.models import Client
    from data import metrics
    today = today or timezone.localdate()
    start, end, pstart, pend = _bounds(period, today)
    targets = targets or {}
    out = {k.key: Kpi(**{f: getattr(k, f) for f in ("key", "label", "group", "owner", "better", "fmt", "default", "help")}) for k in KPIS}
    for k in out.values():
        t = targets.get(k.key, k.default)
        k.target = float(t) if t not in (None, "") else None

    clients = list(Client.objects.exclude(main_site=None).select_related("main_site"))
    out["clients"].actual = len(clients)
    out["new_clients"].actual = sum(1 for c in clients if start <= timezone.localtime(c.created_at).date() <= end)
    out["new_clients"].previous = sum(1 for c in clients if pstart <= timezone.localtime(c.created_at).date() <= pend)

    try:
        from billing.models import Invoice
        month = today.replace(day=1)
        out["billed"].actual = Invoice.objects.filter(month=month).exclude(status="void").aggregate(s=Sum("total_cents"))["s"] or 0
        prev_month = (month - timedelta(days=1)).replace(day=1)
        out["billed"].previous = Invoice.objects.filter(month=prev_month).exclude(status="void").aggregate(s=Sum("total_cents"))["s"] or 0
        out["collected"].actual = Invoice.objects.filter(status="paid", paid_at__gte=_aware(start), paid_at__lte=_aware(end, True)).aggregate(s=Sum("total_cents"))["s"] or 0
        out["collected"].previous = Invoice.objects.filter(status="paid", paid_at__gte=_aware(pstart), paid_at__lte=_aware(pend, True)).aggregate(s=Sum("total_cents"))["s"] or 0
        out["billed"].href = out["collected"].href = "/billing/"
    except ImportError:
        pass

    try:
        from success import health
        rows = health.portfolio(clients, today)
        if rows:
            on_pace = [h for h in rows if not h.progress["total"] or h.expected_pct - h.progress["pct"] <= 20]
            out["on_pace"].actual = 100 * len(on_pace) / len(rows)
            out["healthy"].actual = 100 * sum(h.band == health.HEALTHY for h in rows) / len(rows)
            out["at_risk"].actual = sum(h.band == health.RISK for h in rows)
            out["late_requests"].actual = sum(h.overdue_requests for h in rows)
            promised = sum(h.promised for h in rows)
            out["on_time"].actual = 100 * sum(h.delivered for h in rows) / promised if promised else None
        from success.models import Touchpoint
        tp = Touchpoint.objects.exclude(kind="note")
        out["checkins"].actual = tp.filter(happened_at__gte=_aware(start), happened_at__lte=_aware(end, True)).count()
        out["checkins"].previous = tp.filter(happened_at__gte=_aware(pstart), happened_at__lte=_aware(pend, True)).count()
        for k in ("on_pace", "healthy", "at_risk", "late_requests", "checkins"):
            out[k].href = "/success/"
    except ImportError:
        pass

    from core.models import Fix
    out["fixes_waiting"].actual = Fix.objects.filter(status=Fix.PROPOSED).count()
    out["fixes_waiting"].href = "/fixes/"

    for key, source, metric in (("leads", "crm", "leads"), ("calls", "calls", "calls"), ("clicks", "seo", "clicks"), ("reviews", "local", "reviews")):
        now = prev = None
        for c in clients:
            a = metrics.total(c, source, metric, start, end)
            b = metrics.total(c, source, metric, pstart, pend)
            if a is not None:
                now = (now or 0) + a
            if b is not None:
                prev = (prev or 0) + b
        out[key].actual, out[key].previous = now, prev
    reply = []
    for c in clients:
        v = metrics.total(c, "crm", "response_minutes", start, end)
        if v is not None:
            reply.append(v)
    out["reply"].actual = sorted(reply)[len(reply) // 2] if reply else None

    groups = [(g, [k for k in out.values() if k.group == g]) for g in GROUPS]
    return {"period": period, "start": start, "end": end, "groups": groups,
            "counts": {s: sum(1 for k in out.values() if k.status == s) for s in ("good", "warn", "bad", "none")}}


def needs_you(user):
    """Short list of things for the owner today, each a link into its workspace."""
    from core.models import Fix
    items = []
    try:
        from crm.models import Lead
        n = Lead.objects.filter(stage=Lead.NEW, first_response_at=None).count()
        if n:
            items.append((f"{n} new lead{'s' if n != 1 else ''} waiting for a reply", "/crm/today/", "bad"))
    except ImportError:
        pass
    try:
        from billing.models import Invoice
        failed = Invoice.objects.filter(status="failed").count()
        if failed:
            items.append((f"{failed} payment{'s' if failed != 1 else ''} failed", "/billing/", "bad"))
        draft = Invoice.objects.filter(status="draft").count()
        if draft:
            items.append((f"{draft} invoice{'s' if draft != 1 else ''} to review and send", "/billing/", "warn"))
    except ImportError:
        pass
    try:
        from success.models import Request
        from django.db.models import Q as _Q
        late = Request.objects.filter(status__in=Request.OPEN).filter(_Q(due__lt=timezone.localdate()) | _Q(due=None, created_at__lt=timezone.now() - timedelta(days=14))).count()
        if late:
            items.append((f"{late} client request{'s' if late != 1 else ''} running late", "/success/?show=risk", "warn"))
    except ImportError:
        pass
    fixes = Fix.objects.filter(status=Fix.PROPOSED).count()
    if fixes:
        items.append((f"{fixes} SEO fix{'es' if fixes != 1 else ''} waiting for review", "/fixes/", "warn"))
    try:
        from social.models import Publication
        bad = Publication.objects.filter(status="failed").count()
        if bad:
            items.append((f"{bad} social post{'s' if bad != 1 else ''} failed to publish", "/social/", "bad"))
    except ImportError:
        pass
    return items
