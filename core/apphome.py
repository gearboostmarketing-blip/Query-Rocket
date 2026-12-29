"""Every Rocket opens on the same kind of page as Query Rocket: all of its clients in one dashboard, grouped by agency,
with that app's own numbers and what needs doing. Each app supplies its columns and rows; this draws them."""
from dataclasses import dataclass, field

from django.shortcuts import render

from . import areas
from .models import Agency, Client


@dataclass
class Row:
    client: object
    href: str
    cells: list                       # one value per column
    chips: list = field(default_factory=list)   # [(text, tone)] tone: good, warn, bad, accent, ""
    sub: str = ""


def clients_for(key):
    live, out = areas.live_keys(), []
    for c in Client.objects.select_related("agency", "main_site").prefetch_related("sites").order_by("name"):
        if not c.main_site_id:  # its main site was removed: use what it has left, so the client doesn't vanish from the list
            c.main_site = c.main
        if c.main_site_id and key in areas.client_keys(c, live):
            out.append(c)
    return out


def page(request, *, title, sub, stats, columns, rows, actions=None, empty=""):
    agencies = list(Agency.objects.all())
    pick = request.GET.get("agency", "")
    shown = [r for r in rows if not pick or (pick == "none" and not r.client.agency_id) or (pick.isdigit() and r.client.agency_id == int(pick))]
    groups = []
    for a in agencies + [None]:
        members = [r for r in shown if (r.client.agency_id == (a.id if a else None))]
        if members:
            groups.append({"agency": a, "rows": members})
    return render(request, "core/app_home.html", {
        "title": title, "sub": sub, "stats": stats, "columns": columns, "groups": groups, "actions": actions or [],
        "agencies": agencies if len(agencies) > 1 or any(not r.client.agency_id for r in rows) else [], "agency_pick": pick,
        "has_unassigned": any(not r.client.agency_id for r in rows), "empty": empty, "count": len(rows)})
