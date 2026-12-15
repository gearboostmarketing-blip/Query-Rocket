from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core import areas, security
from core.models import Client, Site

from . import health, requests_, snapshot
from .models import Care, Request, Snapshot, Touchpoint


def _client(site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    if not site.client_id:
        raise Http404
    return site.client_main, site.client


def _date(raw):
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _team():
    return User.objects.filter(is_active=True).order_by("first_name", "username")


@login_required
def home(request):
    """Every client at a glance, worst first."""
    clients = Client.objects.select_related("main_site", "agency").order_by("name")
    rows = health.portfolio([c for c in clients if c.main_site_id])
    show = request.GET.get("show", "")
    if show == "mine":
        rows = [h for h in rows if h.manager and h.manager.id == request.user.id]
    elif show == "risk":
        rows = [h for h in rows if h.band != health.HEALTHY]
    elif show == "checkin":
        rows = [h for h in rows if h.checkin_due]
    today = [h for h in rows if h.checkin_due or h.overdue_requests or h.mood == "worried"]
    return render(request, "success/home.html", {"rows": rows, "show": show, "today": today[:8],
                                                 "counts": {b: sum(h.band == b for h in rows) for b in health.LABEL}})


@login_required
def client(request, site_id):
    site, c = _client(site_id)
    requests_.sync(c)
    care, _ = Care.objects.get_or_create(client=c)
    if request.method == "POST" and request.POST.get("do") == "care":
        if not request.user.is_staff:
            raise Http404
        mid = request.POST.get("manager")
        care.manager = User.objects.filter(id=mid, is_active=True).first() if mid else None
        try:
            care.checkin_days = max(7, min(120, int(request.POST.get("checkin_days") or 30)))
        except ValueError:
            pass
        care.goals = request.POST.get("goals", "").strip()[:4000]
        care.save()
        messages.success(request, "Saved.")
        return redirect("success:client", site_id=site.id)
    h = health.for_client(c)
    return render(request, "success/client.html", {
        "site": site, "client": c, "h": h, "care": care, "team": _team(),
        "touchpoints": c.touchpoints.select_related("by")[:5],
        "open_requests": Request.objects.filter(client=c, status__in=Request.OPEN).select_related("assignee"),
    })


@login_required
def talk(request, site_id):
    """Touchpoints and requests: the running record of the relationship."""
    site, c = _client(site_id)
    requests_.sync(c)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "touch":
            summary = request.POST.get("summary", "").strip()
            if not summary:
                messages.error(request, "Add a line about what was said.")
            else:
                when = _date(request.POST.get("on"))
                Touchpoint.objects.create(
                    client=c, kind=request.POST.get("kind") if request.POST.get("kind") in dict(Touchpoint.KINDS) else Touchpoint.CALL,
                    mood=request.POST.get("mood") if request.POST.get("mood") in dict(Touchpoint.MOODS) else Touchpoint.OKAY,
                    summary=summary[:5000], next_step=request.POST.get("next_step", "").strip()[:200],
                    next_at=_date(request.POST.get("next_at")), by=request.user,
                    happened_at=timezone.make_aware(timezone.datetime.combine(when, timezone.datetime.min.time()).replace(hour=12))
                    if when and when < timezone.localdate() else timezone.now())
                messages.success(request, "Logged.")
        elif do == "request":
            title = request.POST.get("title", "").strip()
            area = request.POST.get("area", "seo")
            if not title:
                messages.error(request, "What did they ask for?")
            else:
                if area not in areas.client_keys(c) or area == "success":
                    area = "seo"
                aid = request.POST.get("assignee")
                req = Request.objects.create(client=c, title=title[:200], detail=request.POST.get("detail", "").strip()[:4000],
                                             area=area, due=_date(request.POST.get("due")), created_by=request.user.get_username(),
                                             assignee=User.objects.filter(id=aid, is_active=True).first() if aid else None)
                if request.POST.get("to_checklist"):
                    requests_.route(req)
                messages.success(request, f"Added to {areas.BY_KEY[area].label}" + (" and this month's checklist." if req.entry_id else "."))
        elif do == "status":
            req = get_object_or_404(Request, id=request.POST.get("id"), client=c)
            status = request.POST.get("status")
            if status in dict(Request.STATUSES):
                if status == Request.DECLINED and not request.POST.get("note", "").strip():
                    messages.error(request, "Say why we're not doing it, so you can tell them.")
                else:
                    requests_.set_status(req, status, request.POST.get("note", ""))
        elif do == "route":
            req = get_object_or_404(Request, id=request.POST.get("id"), client=c)
            requests_.route(req)
        return redirect("success:talk", site_id=site.id)
    return render(request, "success/talk.html", {
        "site": site, "client": c, "touchpoints": c.touchpoints.select_related("by")[:60],
        "requests": Request.objects.filter(client=c).select_related("assignee", "entry")[:80],
        "kinds": Touchpoint.KINDS, "moods": Touchpoint.MOODS, "statuses": Request.STATUSES,
        "req_areas": [areas.BY_KEY[k] for k in areas.client_keys(c) if k != "success"], "team": _team(),
        "today": timezone.localdate(),
    })


@login_required
def snapshots(request, site_id):
    site, c = _client(site_id)
    new_link = None
    if request.method == "POST":
        if request.POST.get("do") == "make":
            snap, token = snapshot.create(c, request.user, request.POST.get("note", ""))
            security.action(request, f"Success: shared a snapshot of {c.name}")
            request.session["snapshot_new"] = snap.id
        elif request.POST.get("do") == "revoke":
            Snapshot.objects.filter(id=request.POST.get("id"), client=c, revoked_at=None).update(revoked_at=timezone.now())
            messages.success(request, "That link no longer works.")
        return redirect("success:snapshots", site_id=site.id)
    snaps = list(Snapshot.objects.filter(client=c)[:30])
    for s in snaps:
        s.link = request.build_absolute_uri(f"/s/{snapshot.token_of(s)}/") if s.live else ""
    new_id = request.session.pop("snapshot_new", None)
    return render(request, "success/snapshots.html", {"site": site, "client": c, "snaps": snaps, "new_id": new_id,
                                                      "preview": snapshot.build(c), "new_link": new_link})


def public(request, token):
    snap = snapshot.find(token)
    if not snap:
        return render(request, "success/public_gone.html", status=404)
    Snapshot.objects.filter(id=snap.id).update(views=snap.views + 1, last_viewed_at=timezone.now())
    resp = render(request, "success/public.html", {"d": snap.data, "snap": snap, "month": date.fromisoformat(snap.data["month"])})
    resp["X-Robots-Tag"] = "noindex, nofollow"
    resp["Referrer-Policy"] = "no-referrer"
    return resp


@login_required
def calendar(request, site_id=None):
    """Writing and social posts together, so whoever looks after a client sees everything going out. Read-only here."""
    from content import calendars
    site = client = None
    if site_id:
        site, client = _client(site_id)
        clients = [client]
    else:
        clients = list(Client.objects.exclude(main_site=None))
    cal = calendars.build(request, clients, calendars.CONTENT_KINDS + calendars.SOCIAL_KINDS, movable=False)
    return render(request, "success/calendar.html", {"site": site, "client": client, "all": not site_id, **cal})
