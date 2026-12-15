from django.urls import reverse
from django.db.models import Count, Q

from .models import Fix, Lesson, Site


def nav(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    from .views_settings import setup_progress
    sites = list(Site.objects.only("id", "name", "url").order_by("name")
                 .annotate(nav_waiting=Count("fixes", filter=Q(fixes__status=Fix.PROPOSED))))
    ops_alert = False
    if request.user.is_superuser:
        from datetime import timedelta

        from django.conf import settings
        from django.utils import timezone

        from .models import HealthSample
        last = HealthSample.objects.only("taken_at", "up").first()
        if not getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
            ops_alert = not last or last.taken_at < timezone.now() - timedelta(minutes=15) or not last.up
    from .checklists import month_start
    from .models import ChecklistEntry
    my_items = ChecklistEntry.objects.filter(checklist__month=month_start(), assignee=request.user, done_at=None).count()
    from . import areas
    user_areas = areas.user_keys(request.user)
    waiting_by_site = {s.id: s.nav_waiting for s in sites}
    # The rail lists clients (one row each, opening the main site); a site with no client gets its own row.
    from .models import Client
    nav_clients = []
    for c in Client.objects.prefetch_related("sites").order_by("name"):
        cs = list(c.sites.all())
        if not cs:
            continue
        main = c.main
        nav_clients.append({"id": c.id, "client": c, "name": c.name, "site_id": main.id, "site_ids": [x.id for x in cs],
                            "domains": " ".join(x.domain for x in cs), "waiting": sum(waiting_by_site.get(x.id, 0) for x in cs)})
    claimed = {i for c in nav_clients for i in c["site_ids"]}
    for x in sites:
        if x.id not in claimed:
            nav_clients.append({"id": None, "name": x.name, "site_id": x.id, "site_ids": [x.id], "domains": x.domain,
                                "waiting": x.nav_waiting})
    nav_clients.sort(key=lambda c: c["name"].lower())
    live = areas.live_keys()
    waiting = 0
    if "crm" in live and "crm" in user_areas:
        try:
            from crm.models import Lead
            waiting = Lead.objects.filter(stage=Lead.NEW, first_response_at=None).count()
        except Exception:
            waiting = 0
    late = 0
    if "success" in live and "success" in user_areas:
        late = _success_badge()
    from . import workspaces as ws
    spaces, here = ws.for_user(request, live, user_areas)
    jump = []
    for c in nav_clients:
        if not c.get("id"):
            continue
        keys = [k for k in areas.client_keys(c["client"], live) if k in user_areas]
        links = []
        for k in keys:
            name = areas.AREA_HOME.get(k)
            try:
                links.append((areas.BY_KEY[k].label, reverse(name, args=[c["site_id"]])))
            except Exception:
                pass
        jump.append({"name": c["name"], "domains": c["domains"], "links": links})
    current_app = ws.app(here)
    if areas.is_client_user(request.user):
        return {"portal_user": areas.client_access(request.user), "app": ws.app("crm"), "user_areas": set(), "live_areas": live}
    return {"live_areas": live, "nav_leads_waiting": waiting, "nav_success": late, "workspaces": spaces, "workspace": here, "jump_clients": jump,
            "app": current_app, "apps": ws.apps_for(request.user, live, spaces),
            "app_clients": ws.clients_in(here, request.user, live, nav_clients),
            "app_items": next((w["items"] for w in spaces if w["key"] == here), []),
            "nav_billing": _billing_badge() if request.user.is_superuser else 0,
            "nav_sites": sites, "nav_clients": nav_clients, "user_areas": user_areas,
            "nav_waiting_by_site": waiting_by_site, "ops_alert": ops_alert, "nav_my_items": my_items, "nav_waiting": sum(s.nav_waiting for s in sites),
            "nav_setup": setup_progress() if request.user.is_superuser else None,
            "nav_lessons": Lesson.objects.filter(status=Lesson.SUGGESTED).count() if request.user.is_superuser else 0}


def _success_badge():
    """Late client requests (past their date, or open two weeks with no date). Cached briefly; never breaks a page."""
    from django.core.cache import cache
    n = cache.get("qr-success-badge")
    if n is None:
        try:
            from datetime import timedelta
            from django.db.models import Q
            from django.utils import timezone
            from success.models import Request
            n = Request.objects.filter(status__in=Request.OPEN).filter(
                Q(due__lt=timezone.localdate()) | Q(due=None, created_at__lt=timezone.now() - timedelta(days=14))).count()
        except Exception:
            n = 0
        cache.set("qr-success-badge", n, 120)
    return n


def _billing_badge():
    """Owners: invoices to make or review this month. Cached briefly; never breaks a page."""
    from django.core.cache import cache
    n = cache.get("qr-billing-badge")
    if n is None:
        try:
            from billing import compute, service
            from billing.models import Invoice, month_start
            month = month_start()
            have = service.existing(month)
            to_make = sum(1 for p in compute.payers(month) if p.billable and p.key not in have)
            n = to_make + sum(1 for i in have.values() if i.status == Invoice.DRAFT)
        except Exception:
            n = 0
        cache.set("qr-billing-badge", n, 120)
    return n
