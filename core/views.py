from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Case, Count, Q, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import ai, conf, metrics
from .auth import staff_for_changes
from .forms import ProfileForm, SiteForm
from .models import Fix, Issue, Page, Site
from .rules import rule
from .serp_width import DESCRIPTION_MAX_PX, TITLE_MAX_PX, description_width, title_width
from .tasks import start_crawl

def _count(model, **filters):
    """Per-site count as a subquery, so counting pages, issues and fixes never multiplies rows."""
    from django.db.models import IntegerField, OuterRef, Subquery
    from django.db.models.functions import Coalesce
    qs = model.objects.filter(site=OuterRef("pk"), **filters).order_by().values("site").annotate(c=Count("id")).values("c")
    return Coalesce(Subquery(qs, output_field=IntegerField()), 0)


@login_required
def dashboard(request):
    form = SiteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        site = form.save()
        start_crawl(site)
        messages.success(request, f"Added {site.name}. First crawl started.")
        return redirect("site_detail", site_id=site.id)
    sites = list(Site.objects.select_related("connector", "autopilot", "client").order_by("name").annotate(
        page_total=_count(Page),
        critical=_count(Issue, severity=Issue.CRITICAL),
        warning=_count(Issue, severity=Issue.WARNING),
        notice=_count(Issue, severity=Issue.NOTICE),
        waiting=_count(Fix, status=Fix.PROPOSED),
    ))
    summary = {
        "sites": len(sites),
        "waiting": sum(s.waiting for s in sites),
        "critical": sum(s.critical for s in sites),
        "connected": sum(1 for s in sites if getattr(getattr(s, "connector", None), "is_connected", False)),
    }
    from .models import Agency, Client
    agencies = list(Agency.objects.all())
    pick = request.GET.get("agency", "")
    shown = [s for s in sites if not pick or (pick == "none" and not (s.client and s.client.agency_id))
             or (pick.isdigit() and s.client and s.client.agency_id == int(pick))]
    return render(request, "core/dashboard.html", {"sites": sites, "form": form, "summary": summary, "clients": Client.objects.all(),
                                                   "groups": _dashboard_groups(shown, agencies), "agencies": agencies,
                                                   "agency_pick": pick, "has_unassigned": any(not (s.client and s.client.agency_id) for s in sites),
                                                   "ai_enabled": ai.ai_enabled()})


def _dashboard_groups(sites, agencies):
    """Sites arranged as agency → client → sites. Each client carries its sites' combined counts."""
    by_client = {}
    for s in sites:
        by_client.setdefault(s.client_id, []).append(s)
    clients = []
    for cid, members in by_client.items():
        c = members[0].client
        main_id = c.main.id if c and c.main else None
        members.sort(key=lambda x: (x.id != main_id, x.id))
        clients.append({"client": c, "agency_id": c.agency_id if c else None, "sites": members, "multi": len(members) > 1,
                        "critical": sum(m.critical for m in members), "waiting": sum(m.waiting for m in members),
                        "name": c.name if c else members[0].name})
    clients.sort(key=lambda x: x["name"].lower())
    groups = [{"agency": a, "clients": [c for c in clients if c["agency_id"] == a.id]} for a in agencies]
    groups.append({"agency": None, "clients": [c for c in clients if not c["agency_id"]]})
    return [g for g in groups if g["clients"]]


@login_required
def site_detail(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    pages = site.pages.annotate(**{
        "n_critical": Count("issues", filter=Q(issues__severity=Issue.CRITICAL)),
        "n_warning": Count("issues", filter=Q(issues__severity=Issue.WARNING)),
        "n_notice": Count("issues", filter=Q(issues__severity=Issue.NOTICE)),
    })

    page_type = request.GET.get("type", "")
    show = request.GET.get("show", "")
    q = request.GET.get("q", "").strip()
    if page_type:
        pages = pages.filter(page_type=page_type)
    if show == "problems":
        pages = pages.filter(Q(n_critical__gt=0) | Q(n_warning__gt=0))
    elif show == "errors":
        pages = pages.filter(Q(status_code__gte=400) | Q(status_code__isnull=True))
    if q:
        pages = pages.filter(Q(url__icontains=q) | Q(title__icontains=q))
    pages = pages.order_by("-n_critical", "-n_warning", "url")
    page_obj = Paginator(pages, 50).get_page(request.GET.get("p"))

    issue_groups = (
        site.issues.values("code", "severity", "rule")
        .annotate(n=Count("id"))
        .order_by("severity", "-n")
    )
    titles = {}
    for i in site.issues.order_by().values("code", "title"):
        titles.setdefault(i["code"], i["title"])
    groups = []
    for g in issue_groups:
        groups.append({**g, "label": _group_label(g["code"], titles.get(g["code"], g["code"])), "rule_info": rule(g["rule"])})
    groups.sort(key=lambda g: (Issue.SEVERITY_ORDER[g["severity"]], -g["n"]))

    totals = site.issues.aggregate(**{
        "critical": Count("id", filter=Q(severity=Issue.CRITICAL)),
        "warning": Count("id", filter=Q(severity=Issue.WARNING)),
        "notice": Count("id", filter=Q(severity=Issue.NOTICE)),
    })
    type_counts = site.pages.exclude(page_type="").values("page_type").annotate(n=Count("id")).order_by("-n")
    type_labels = dict(Page.PAGE_TYPES)

    from django.core.cache import cache

    from .index_speed import summary as index_speed_summary
    return render(request, "core/site_detail.html", {
        "site": site,
        "gview": index_speed_summary(site),
        "gview_notes": [n for n in (cache.get(f"qr-index-note:{site.id}"), cache.get(f"qr-speed-note:{site.id}")) if n],
        "page_obj": page_obj,
        "groups": groups,
        "totals": totals,
        "issue_total": sum(totals.values()),
        "page_total": site.pages.count(),
        "type_counts": [{"key": t["page_type"], "label": type_labels.get(t["page_type"], t["page_type"]), "n": t["n"]} for t in type_counts],
        "filters": {"type": page_type, "show": show, "q": q},
        "crawl": site.latest_crawl,
        "active_crawl": site.active_crawl,
        "recent_crawls": site.crawls.all()[:5],
        "profile": site.profile or {},
        "ai_enabled": ai.ai_enabled(),
        "connector": getattr(site, "connector", None),
        "autopilot": getattr(site, "autopilot", None),
        "fixes_waiting": site.fixes.filter(status="proposed").count(),
        "google_link": getattr(site, "google", None),
        "perf": metrics.site_summary(site) if getattr(site, "google", None) else None,
        "wins": metrics.closest_wins(site, limit=10) if getattr(site, "google", None) else [],
        "plugins": list(site.pages.exclude(seo_plugin="").values_list("seo_plugin", flat=True).distinct()),
    })


GROUP_LABELS = {
    "title_too_wide": "Titles likely cut off in Google",
    "meta_too_wide": "Meta descriptions likely cut off",
    "title_duplicate": "Duplicate titles",
    "meta_duplicate": "Duplicate meta descriptions",
    "img_alt_missing": "Pages with images missing alt text",
    "links_broken": "Pages with broken internal links",
    "links_redirect": "Pages linking through redirects",
    "thin_content": "Thin content pages",
    "slow_response": "Slow server responses",
    "http_error": "URLs returning errors",
    "h1_multiple": "Pages with more than one H1",
}


def _group_label(code, sample_title):
    return GROUP_LABELS.get(code, sample_title)


@login_required
def site_issues(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    code = request.GET.get("code", "")
    issues = site.issues.select_related("page")
    if code:
        issues = issues.filter(code=code)
    issues = issues.annotate(sev=Case(When(severity=Issue.CRITICAL, then=0), When(severity=Issue.WARNING, then=1), default=2)).order_by("sev", "code", "page__url")
    first = issues.first()
    shown = Paginator(issues, 100).get_page(request.GET.get("p"))
    from .coverage import explain
    shown.object_list = explain(site, shown.object_list)
    return render(request, "core/site_issues.html", {
        "site": site,
        "issues": shown,
        "code": code,
        "heading": _group_label(code, first.title) if (code and first) else "All issues",
        "rule_info": rule(first.rule) if first else None,
    })


@login_required
@require_POST
def site_crawl(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    if site.active_crawl:
        messages.info(request, "A crawl is already running for this site.")
    else:
        start_crawl(site)
        messages.success(request, "Crawl started.")
    return redirect("site_detail", site_id=site.id)


@login_required
def site_status(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    run = site.latest_crawl
    if not run:
        return JsonResponse({"status": "none"})
    return JsonResponse({
        "status": run.status, "stage": run.stage, "pages": run.pages_crawled,
        "issues": run.issues_found, "error": run.error,
    })


@login_required
def profile_edit(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    if request.method == "POST":
        form = ProfileForm(request.POST)
        if form.is_valid():
            site.profile = form.to_profile(site.profile)
            site.profile_confirmed = True
            site.profile_updated_at = timezone.now()
            site.save()
            messages.success(request, "Profile confirmed. Query Rocket will use it for every decision on this site.")
            return redirect("site_detail", site_id=site.id)
    else:
        form = ProfileForm.from_profile(site.profile)
    return render(request, "core/profile_edit.html", {"site": site, "form": form, "profile": site.profile or {}})


@login_required
@staff_for_changes
@require_POST
def site_delete(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    if request.POST.get("confirm_name", "").strip() == site.name:
        name = site.name
        site.delete()
        messages.success(request, f"Removed {name} and all of its crawl data.")
        return redirect("dashboard")
    messages.error(request, "Type the client name exactly to remove the site.")
    return redirect("site_detail", site_id=site.id)


@login_required
def page_detail(request, page_id):
    page = get_object_or_404(Page.objects.select_related("site"), id=page_id)
    issues = sorted(page.issues.all(), key=lambda i: Issue.SEVERITY_ORDER[i.severity])
    return render(request, "core/page_detail.html", {
        "page": page,
        "site": page.site,
        "issues": [{"obj": i, "rule_info": rule(i.rule)} for i in issues],
        "stats": metrics.page_stats(page),
        "title_px": title_width(page.title), "title_max": TITLE_MAX_PX,
        "desc_px": description_width(page.meta_description), "desc_max": DESCRIPTION_MAX_PX,
        "title_pct": min(100, round(title_width(page.title) / TITLE_MAX_PX * 100)) if page.title else 0,
        "desc_pct": min(100, round(description_width(page.meta_description) / DESCRIPTION_MAX_PX * 100)) if page.meta_description else 0,
    })


@login_required
def site_speed(request, site_id):
    """PageSpeed for every tested page, what's slowing each one down, and buttons to test more."""
    from .index_speed import SPEED_FRESH_DAYS, _indexable, speed_state
    site = get_object_or_404(Site, id=site_id)
    pages = list(_indexable(site).order_by("url"))
    tested = sorted((p for p in pages if p.psi_checked_at or p.psi_error),
                    key=lambda p: (p.path != "/", p.psi_score if p.psi_score is not None else -1, p.url))
    scores = [p.psi_score for p in tested if p.psi_score is not None]
    return render(request, "core/site_speed.html", {
        "site": site, "tested": tested, "untested": [p for p in pages if not p.psi_checked_at and not p.psi_error],
        "state": speed_state(site), "average": round(sum(scores) / len(scores)) if scores else None,
        "good": sum(s >= 90 for s in scores), "slow": sum(s < 50 for s in scores), "failed": sum(bool(p.psi_error) for p in tested),
        "has_key": bool(conf.get("PAGESPEED_API_KEY")), "fresh_days": SPEED_FRESH_DAYS, "per_run": settings.SPEED_PAGES_PER_SITE,
    })


@login_required
@require_POST
def site_google_check(request, site_id, what):
    """Check Google indexing or mobile speed now, in the background."""
    from .tasks_google import check_site_index, check_site_speed
    site = get_object_or_404(Site, id=site_id)
    if what == "index":
        check_site_index.delay(site.id, force=True)
        messages.success(request, "Asking Google about each page. Results show here in a few minutes.")
    else:
        from django.core.cache import cache

        from .index_speed import speed_state
        if speed_state(site).get("running"):
            messages.info(request, "A speed test is already running.")
            return redirect("site_speed", site_id=site.id)
        ids = [int(i) for i in request.POST.getlist("page") if i.isdigit()][:20]
        cache.set(f"qr-speed-run:{site.id}", {"running": True, "done": 0, "total": len(ids) or 0, "now": ""}, 60 * 60)
        check_site_speed.delay(site.id, force=True, page_ids=ids or None)
        messages.success(request, "Testing now. Each page takes about a minute, and results fill in below.")
        return redirect("site_speed", site_id=site.id)
    return redirect("site_detail", site_id=site.id)
