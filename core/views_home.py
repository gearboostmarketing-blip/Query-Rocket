"""Home: what needs someone today, then every client on one line."""
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from . import areas, checklists
from .models import Client, Fix, Issue, Site, SiteChecklist, SiteConnector, TrackedKeyword

DAYS = 28


def unanswered_reviews():
    from localrocket.models import Review
    return Review.objects.filter(reply="", created_at__gte=timezone.now() - timedelta(days=90))


def _s(n, one, many=None):
    return f"{n} {one if n == 1 else many or one + 's'}"


def needs_you(user, mine, live):
    """[(what, detail, button, link)], most urgent first."""
    from django.utils.timesince import timesince
    out = []
    if "crm" in mine and "crm" in live:
        from crm.models import Lead
        waiting = Lead.objects.filter(stage=Lead.NEW, first_response_at=None).select_related("client").order_by("created_at")
        n = waiting.count()
        if n:
            old = waiting[0]
            out.append((f"{_s(n, 'new lead')} waiting for a reply", f"Oldest: {timesince(old.created_at, depth=1)}, {old.client.name}", "Reply", reverse("crm:today_all")))
    if "local" in mine and "local" in live:
        reviews = unanswered_reviews().select_related("client").order_by("rating", "-created_at")
        n = reviews.count()
        if n:
            low = reviews[0]
            detail = f"Lowest: {_s(low.rating, 'star')}, {low.client.name}" if low.rating else low.client.name
            main = low.client.main
            out.append((f"{_s(n, 'review')} to answer", detail, "Answer", reverse("local:reviews", args=[main.id]) if main else reverse("local:home")))
    if "seo" in mine:
        broken = list(SiteConnector.objects.exclude(secret_enc="").exclude(last_error="").select_related("site"))
        if broken:
            first = broken[0]
            out.append((f"{_s(len(broken), 'site')} lost {'its' if len(broken) == 1 else 'their'} connection",
                        f"{first.site.name}: {first.last_error}"[:170], "See how to fix", reverse("site_connect", args=[first.site_id]) if user.is_staff else reverse("site_detail", args=[first.site_id])))
        fixes = Fix.objects.filter(status=Fix.PROPOSED)
        n = fixes.count()
        if n:
            out.append((f"{_s(n, 'fix', 'fixes')} ready to approve", f"{_s(fixes.values('site').distinct().count(), 'site')}. Every one passed its checks", "Review", reverse("all_fixes")))
    return out


def _site_state(sites, critical):
    """The one thing worth knowing about a client's sites: (words, tone)."""
    for s in sites:
        c = getattr(s, "connector", None)
        if c and c.secret_enc and c.last_error:
            return "Not connected", "bad"
    for s in sites:
        run = s.latest_crawl
        if run and run.status == "failed":
            return "Last check failed", "bad"
    if not any(s.last_crawled_at for s in sites):
        return "Not checked yet", "muted"
    n = sum(critical.get(s.id, 0) for s in sites)
    if n:
        return _s(n, "critical issue"), "warn"
    return "Healthy", "good"


def client_rows(mine, live):
    now = timezone.now()
    start, before = now - timedelta(days=DAYS), now - timedelta(days=DAYS * 2)
    critical = dict(Issue.objects.filter(severity=Issue.CRITICAL).values("site").annotate(n=Count("id")).values_list("site", "n"))
    top = {r["site"]: r for r in TrackedKeyword.objects.values("site").annotate(
        now=Count("id", filter=Q(position__lte=10)), was=Count("id", filter=Q(previous__lte=10)), total=Count("id"))}
    leads, month = {}, checklists.month_start()
    if "crm" in mine and "crm" in live:
        from crm.models import Lead
        leads = {r["client"]: r for r in Lead.objects.filter(created_at__gte=before).values("client").annotate(
            now=Count("id", filter=Q(created_at__gte=start)), was=Count("id", filter=Q(created_at__lt=start)))}
    done = {r["site__client"]: r for r in SiteChecklist.objects.filter(month=month).values("site__client").annotate(
        total=Count("entries"), done=Count("entries", filter=Q(entries__done_at__isnull=False)))}
    rows = []
    for c in Client.objects.select_related("agency").prefetch_related("sites__connector", "sites__crawls").order_by("name"):
        sites, main = list(c.sites.all()), c.main
        if not main:
            continue
        kw = [top[s.id] for s in sites if s.id in top]
        t_now, t_was = sum(k["now"] for k in kw), sum(k["was"] for k in kw)
        rows.append({
            "client": c, "main": main, "n_sites": len(sites), "state": _site_state(sites, critical),
            "href": reverse("site_detail", args=[main.id]) if "seo" in mine else reverse("local:reviews", args=[main.id]) if "local" in mine else reverse("crm:pipeline", args=[main.id]) if "crm" in mine and "crm" in live else "#",
            "top": {"n": t_now, "d": t_now - t_was} if kw else None, "rating": main.place_rating, "reviews": main.place_reviews,
            "leads": {"n": leads[c.id]["now"], "d": leads[c.id]["now"] - leads[c.id]["was"]} if c.id in leads else None,
            "check": done.get(c.id)})
    return rows


@login_required
def home(request):
    mine, live = areas.user_keys(request.user), areas.live_keys()
    return render(request, "core/home.html", {
        "todo": needs_you(request.user, mine, live), "rows": client_rows(mine, live), "show_leads": "crm" in mine and "crm" in live,
        "show_seo": "seo" in mine, "show_local": "local" in mine and "local" in live,
        "loose": Site.objects.filter(client=None).count()})
