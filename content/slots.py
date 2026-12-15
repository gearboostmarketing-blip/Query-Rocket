"""Plan commitments become dated calendar slots, so "3 Facebook posts a week" shows up as 3 things to write each week.

Slots are made for this month and next, and are idempotent: the same commitment and date never makes two items.
When a commitment is removed or shrinks, its future slots that nobody started are removed too.
"""
import calendar
from datetime import date, timedelta

from django.utils import timezone

from core import plans

from .models import Item

AREAS = ("content", "social", "email", "local")
WEEK_SPREAD = {1: [1], 2: [1, 3], 3: [0, 2, 4], 4: [0, 1, 3, 4], 5: [0, 1, 2, 3, 4], 6: [0, 1, 2, 3, 4, 5], 7: [0, 1, 2, 3, 4, 5, 6]}


def kind_for(c):
    """(kind, platform) for a commitment, from its area and wording. None when it isn't content (e.g. a meeting)."""
    w = c["what"].lower()
    if "meeting" in w or "call" in w and "check" in w or "review with" in w:
        return None
    if c["area"] == "social" or any(p in w for p in ("facebook", "instagram", "linkedin", "social", "reel", "tiktok")):
        for p in ("facebook", "instagram", "linkedin", "tiktok"):
            if p in w:
                return Item.SOCIAL, p
        return Item.SOCIAL, ""
    if "business profile" in w or "gbp" in w or (c["area"] == "local" and "post" in w):
        return Item.GBP, ""
    if c["area"] == "local":
        return None  # review replies, photos: checklist work, not content
    if c["area"] == "email" or "email" in w or "newsletter" in w:
        return Item.EMAIL, ""
    if "magnet" in w or "guide" in w and "pdf" in w:
        return Item.MAGNET, ""
    if "video" in w or "reel" in w:
        return Item.VIDEO, ""
    if "page" in w:
        return Item.PAGE, ""
    if c["area"] == "content" or "blog" in w or "article" in w or "post" in w:
        return Item.BLOG, ""
    return None


def dates_for(c, month):
    days = calendar.monthrange(month.year, month.month)[1]
    last = month.replace(day=days)
    n = c["count"]
    if c["per"] == "week":
        out = []
        d = month - timedelta(days=month.weekday())  # Monday of the first week
        while d <= last:
            for off in WEEK_SPREAD.get(min(n, 7), list(range(7))):
                x = d + timedelta(days=off)
                if month <= x <= last:
                    out.append(x)
            d += timedelta(days=7)
        return out
    if c["per"] == "quarter" and month.month not in (1, 4, 7, 10):
        return []
    n = min(n, days)
    return [month + timedelta(days=int((i + 0.5) * days / n)) for i in range(n)]


def sync_client(client, months=None):
    """Make (and tidy) slots for this month and next. Returns how many were made."""
    today = timezone.localdate()
    this = today.replace(day=1)
    nxt = (this + timedelta(days=32)).replace(day=1)
    months = months or [this, nxt]
    plan = plans.plan_for(client, create=False)
    commitments = [c for c in (plan.commitments if plan else []) if c.get("area") in AREAS and c.get("area") in (client.areas or [])]
    wanted = set()
    made = 0
    for c in commitments:
        kp = kind_for(c)
        if not kp:
            continue
        for month in months:
            for i, d in enumerate(dates_for(c, month)):
                slot = f"{d.isoformat()}#{i}"
                wanted.add((c["id"], slot))
                _, new = Item.objects.get_or_create(client=client, commitment=c["id"], slot=slot, defaults={
                    "kind": kp[0], "platform": kp[1], "due": d, "title": c["what"] if c["count"] == 1 else "",
                    "assignee_id": c.get("who") or None})
                made += int(new)
    # Slots of removed or smaller commitments that nobody has started.
    for it in Item.objects.filter(client=client, due__gte=today, status=Item.IDEA, body="").exclude(commitment=""):
        if (it.commitment, it.slot) not in wanted:
            it.delete()
    return made


def progress(client, month, kinds=None):
    """{commitment id: (done, total, what)} for the month: how the client's plan is being delivered."""
    plan = plans.plan_for(client, create=False)
    names = {c["id"]: c["what"] for c in (plan.commitments if plan else [])}
    end = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    out = {}
    qs = Item.objects.filter(client=client, due__gte=month, due__lte=end).exclude(commitment="")
    if kinds:
        qs = qs.filter(kind__in=kinds)
    for it in qs:
        d, t, w = out.get(it.commitment, (0, 0, names.get(it.commitment, it.get_kind_display())))
        out[it.commitment] = (d + int(it.is_done), t + 1, w)
    return out


def tick_checklist(client, month):
    """When every slot of a commitment this month is approved or published, tick its checklist task."""
    from core.models import ChecklistEntry
    for cid, (done, total, _) in progress(client, month).items():
        if total and done >= total:
            ChecklistEntry.objects.filter(checklist__site__client=client, checklist__month=month, plan_key=cid,
                                          done_at=None).update(done_at=timezone.now(), done_auto=True)
