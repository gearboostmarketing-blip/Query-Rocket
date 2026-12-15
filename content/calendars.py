"""One month grid, shared by Copy Rocket (writing), Post Rocket (social and Google posts) and Success Rocket (both,
read-only). Each app passes its own kinds, and each item links to the app that edits it, if the person has that app."""
import calendar
from datetime import date, timedelta

from django.urls import reverse
from django.utils import timezone

from core import areas

from .models import Item, Meeting

CONTENT_KINDS = ("blog", "page", "magnet", "video", "email", "other")
SOCIAL_KINDS = ("social", "gbp")


def month_of(request):
    try:
        y, m = (int(x) for x in request.GET.get("m", "").split("-")[:2])
        return date(y, m, 1)
    except ValueError:
        return timezone.localdate().replace(day=1)


def item_link(item, user_keys):
    """Where an item is edited, or "" when the person doesn't have that app."""
    if item.kind in SOCIAL_KINDS:
        return reverse("social:post", args=[item.id]) if "social" in user_keys else ""
    return reverse("content:item", args=[item.id]) if "content" in user_keys else ""


def build(request, clients, kinds, month=None, meetings=True, movable=True):
    from .views import meeting_dates
    month = month or month_of(request)
    last = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    mine = areas.user_keys(request.user)
    items = list(Item.objects.filter(client__in=clients, kind__in=kinds, due__gte=month, due__lte=last).select_related("client", "assignee"))
    today = timezone.localdate()
    for i in items:
        i.late = i.due < today and not i.is_done
        i.href = item_link(i, mine)
        i.move = ""
        if movable and i.href:
            i.move = reverse("social:move" if i.kind in SOCIAL_KINDS else "content:move", args=[i.id])
    if request.GET.get("mine") == "1":
        items = [i for i in items if i.assignee_id in (None, request.user.id)]
    meets = []
    if meetings:
        for mt in Meeting.objects.filter(client__in=clients, active=True).select_related("client"):
            meets += [(d, mt) for d in meeting_dates(mt, month, last)]
    start = month - timedelta(days=month.weekday())
    weeks, d = [], start
    while True:
        if d.weekday() == 0:
            weeks.append([])
        weeks[-1].append({"date": d, "in": d.month == month.month, "today": d == today,
                          "items": [i for i in items if i.due == d], "meetings": [(t, m) for t, m in meets if timezone.localtime(t).date() == d]})
        d += timedelta(days=1)
        if d > last and d.weekday() == 0:
            break
    return {"month": month, "weeks": weeks, "prev": (month - timedelta(days=1)).replace(day=1), "next": last + timedelta(days=1),
            "late": sum(1 for i in items if i.late), "kinds": [(k, l) for k, l in Item.KINDS if k in kinds]}
