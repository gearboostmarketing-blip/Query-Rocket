"""One number per client, with the reasons behind it. Every reason is something a person can act on."""
import calendar
from dataclasses import dataclass, field
from datetime import timedelta

from django.utils import timezone

from core import checklists

HEALTHY, WATCH, RISK = "healthy", "watch", "risk"
LABEL = {HEALTHY: "Healthy", WATCH: "Watch", RISK: "At risk"}

# (source, metric, smallest earlier number worth comparing, label)
RESULTS = [("crm", "leads", 5, "Leads"), ("calls", "calls", 10, "Calls"), ("seo", "clicks", 50, "Google clicks"),
           ("web", "visitors", 100, "Website visitors"), ("local", "views", 100, "Google profile views")]


@dataclass
class Health:
    client: object
    score: int = 100
    reasons: list = field(default_factory=list)   # [(points, text)]
    progress: dict = field(default_factory=dict)
    expected_pct: int = 0
    by_area: list = field(default_factory=list)   # [(area label, done, total)]
    promised: int = 0
    delivered: int = 0
    last_contact: object = None
    days_since: int = None
    next_checkin: object = None
    checkin_due: bool = False
    mood: str = ""
    open_requests: int = 0
    overdue_requests: int = 0
    last_month: dict = None
    invoice: object = None
    results: list = field(default_factory=list)   # [(label, now, before, change pct)]
    manager: object = None

    @property
    def band(self):
        return HEALTHY if self.score >= 75 else WATCH if self.score >= 50 else RISK

    @property
    def band_label(self):
        return LABEL[self.band]

    def hit(self, points, text):
        self.score = max(0, self.score - points)
        self.reasons.append((points, text))


def results(client, today=None):
    from data import metrics
    today = today or timezone.localdate()
    end = today - timedelta(days=1)
    out = []
    for source, metric, floor, label in RESULTS:
        now = metrics.total(client, source, metric, end - timedelta(days=29), end)
        before = metrics.total(client, source, metric, end - timedelta(days=59), end - timedelta(days=30))
        if now is None and before is None:
            continue
        now, before = now or 0, before or 0
        change = round(100 * (now - before) / before) if before else None
        out.append({"source": source, "metric": metric, "label": label, "now": now, "before": before,
                    "change": change, "floor": floor})
    return out


def for_client(client, today=None):
    from core import areas
    from .models import Care, Request

    today = today or timezone.localdate()
    h = Health(client)
    month = checklists.month_start(today)
    days = calendar.monthrange(today.year, today.month)[1]

    # 1. This month's work against where it should be by now.
    h.progress = checklists.client_progress(client, month)
    h.expected_pct = round(100 * today.day / days)
    gap = h.expected_pct - h.progress["pct"]
    if h.progress["total"] and gap > 40:
        h.hit(30, f"This month is {h.progress['pct']}% done; by now it should be near {h.expected_pct}%")
    elif h.progress["total"] and gap > 20:
        h.hit(15, f"This month is {h.progress['pct']}% done; by now it should be near {h.expected_pct}%")
    from core.models import ChecklistEntry
    counts = {}
    for area, done in ChecklistEntry.objects.filter(checklist__site__client=client, checklist__month=month).values_list("area", "done_at"):
        d, t = counts.get(area, (0, 0))
        counts[area] = (d + int(done is not None), t + 1)
    h.by_area = [(a.label, *counts[a.key]) for a in areas.AREAS if a.key in counts]

    # 2. What the plan promised that should be out by now.
    try:
        from content.models import Item
        due = Item.objects.filter(client=client, due__gte=month, due__lt=today).exclude(commitment="")
        h.promised = due.count()
        h.delivered = due.filter(status__in=(Item.APPROVED, Item.DONE)).count()
    except ImportError:
        pass
    missing = h.promised - h.delivered
    if missing > 0:
        h.hit(min(25, 8 * missing), f"{missing} planned piece{'s' if missing != 1 else ''} past due")

    # 3. When we last spoke, and how they felt.
    care = Care.objects.filter(client=client).select_related("manager").first()
    every = care.checkin_days if care else 30
    h.manager = care.manager if care else None
    contact = client.touchpoints.exclude(kind="note").first()
    latest = client.touchpoints.first()
    if contact:
        h.last_contact = contact.happened_at
        h.days_since = (today - timezone.localtime(contact.happened_at).date()).days
        h.next_checkin = contact.next_at or (timezone.localtime(contact.happened_at).date() + timedelta(days=every))
    else:
        h.next_checkin = today
    h.checkin_due = h.next_checkin <= today
    if not contact:
        h.hit(15, "No check-in logged yet")
    elif h.days_since > 2 * every:
        h.hit(25, f"No contact in {h.days_since} days")
    elif h.days_since > every:
        h.hit(15, f"No contact in {h.days_since} days")
    if latest:
        h.mood = latest.mood
        if latest.mood == "worried":
            h.hit(20, "Worried at the last check-in")

    # 4. What they asked for.
    reqs = list(Request.objects.filter(client=client, status__in=Request.OPEN))
    h.open_requests = len(reqs)
    h.overdue_requests = sum(r.overdue_on(today) for r in reqs)
    if h.overdue_requests:
        h.hit(min(30, 10 * h.overdue_requests), f"{h.overdue_requests} request{'s' if h.overdue_requests != 1 else ''} overdue")

    # 5. Last month: closed out, billed, paid.
    last = checklists.month_start(month - timedelta(days=1))
    h.last_month = checklists.closeout_status(client, last)
    if today.day > 5 and h.last_month["progress"]["total"] and not h.last_month["closed"]:
        h.hit(10, f"{last:%B} isn't closed out")
    try:
        from billing.models import Invoice
        h.invoice = Invoice.objects.filter(client=client, month=last).exclude(status="void").first()
        if h.invoice and h.invoice.status == "failed":
            h.hit(15, f"{last:%B} payment failed")
    except ImportError:
        pass

    # 6. Results: a sharp drop is worth a call before they notice.
    h.results = results(client, today)
    for r in h.results:
        if r["change"] is not None and r["change"] <= -30 and r["before"] >= r["floor"] and r["metric"] in ("leads", "clicks", "calls"):
            h.hit(15 if r["metric"] == "leads" else 10, f"{r['label']} down {-r['change']}% on the month before")
    h.reasons.sort(key=lambda x: -x[0])
    return h


def portfolio(clients, today=None):
    rows = [for_client(c, today) for c in clients]
    rows.sort(key=lambda h: (h.score, h.client.name))
    return rows
