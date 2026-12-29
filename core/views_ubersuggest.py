"""Connect Ubersuggest, choose each site's project, and show the Keywords page."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import ubersuggest
from .auth import staff_for_changes
from .models import Fix, Site, TrackedKeyword, UbersuggestLink
from .tasks_keywords import match_projects, sync_site_keywords, sync_site_links

staff_only = user_passes_test(lambda u: u.is_active and u.is_staff)
PLACES = {2840: "the United States", 2826: "the United Kingdom", 2124: "Canada", 2036: "Australia"}


@login_required
def home(request):
    acct = ubersuggest.account()
    names = {p["id"]: p for p in (acct.projects if acct else [])}
    links = list(UbersuggestLink.objects.select_related("site").order_by("site__name"))
    for link in links:
        link.project = names.get(link.project_id)
    used = {link.project_id for link in links}
    return render(request, "core/ubersuggest.html", {
        "acct": acct, "links": links, "unlinked": Site.objects.exclude(ubersuggest__isnull=False).order_by("name"),
        "spare": [p for p in names.values() if p["id"] not in used], "redirect_uri": ubersuggest.redirect_uri()})


@login_required
@staff_only
@require_POST
def connect(request):
    try:
        url, keep = ubersuggest.start_sign_in()
    except ubersuggest.UbersuggestError as exc:
        messages.error(request, str(exc))
        return redirect("ubersuggest_home")
    request.session["ubersuggest_oauth"] = keep
    return redirect(url)


@login_required
@staff_only
def callback(request):
    kept = request.session.pop("ubersuggest_oauth", None)
    if not kept or request.GET.get("state") != kept["state"]:
        messages.error(request, "That sign-in link expired. Try connecting again.")
    elif request.GET.get("error") or not request.GET.get("code"):
        messages.error(request, "Ubersuggest sign-in was cancelled. Nothing changed.")
    else:
        try:
            ubersuggest.finish_sign_in(request.GET["code"], kept)
        except ubersuggest.UbersuggestError as exc:
            messages.error(request, str(exc))
        else:
            match_projects.delay()
            messages.success(request, "Ubersuggest is connected. Matching your projects to your sites and reading rankings now. Give it a few minutes.")
    return redirect("ubersuggest_home")


@login_required
@staff_only
@require_POST
def refresh(request):
    match_projects.delay()
    messages.success(request, "Reading everything from Ubersuggest again. Give it a few minutes.")
    return redirect("ubersuggest_home")


@login_required
@staff_only
@require_POST
def disconnect(request):
    acct = ubersuggest.account()
    if acct:
        acct.delete()
    messages.success(request, "Disconnected. Rankings already read stay here, but they won't update.")
    return redirect("ubersuggest_home")


@login_required
@staff_for_changes
@require_POST
def pick_project(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    acct, pid = ubersuggest.account(), request.POST.get("project", "")
    if not acct or pid not in {p["id"] for p in acct.projects}:
        messages.error(request, "Pick a project from the list.")
        return redirect("site_keywords", site_id=site.id)
    link = UbersuggestLink.objects.filter(site=site).first()
    if link and link.project_id != pid:
        # another project's numbers must never show under this one
        TrackedKeyword.objects.filter(site=site, source=ubersuggest.SOURCE).delete()
        link.delete()
        link = None
    link = link or UbersuggestLink.objects.create(site=site, project_id=pid)
    sync_site_keywords.delay(link.id)
    sync_site_links.delay(link.id)
    messages.success(request, "Reading this site's keywords now. Give it a minute, then reload.")
    return redirect("site_keywords", site_id=site.id)


@login_required
def site_keywords(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    acct, link = ubersuggest.account(), UbersuggestLink.objects.filter(site=site).first()
    phrase, found, problem = " ".join(request.POST.get("phrase", "").split())[:80], None, ""
    if request.method == "POST" and phrase and acct:
        key = f"ubersuggest-ideas:{site.id}:{phrase.lower().encode().hex()[:200]}"
        found = cache.get(key)
        if found is None:
            try:
                found = ubersuggest.ideas(site, phrase)
                cache.set(key, found, 60 * 60 * 24)
            except ubersuggest.UbersuggestError as exc:
                problem = str(exc)
    order = {TrackedKeyword.RANKED: 0, TrackedKeyword.UNSETTLED: 1, TrackedKeyword.PENDING: 2, TrackedKeyword.NOT_RANKED: 3}
    rows = sorted(TrackedKeyword.objects.filter(site=site), key=lambda k: (order[k.state], k.position or 0, -(k.volume or 0), k.keyword))
    places = {k.loc_id for k in rows}
    for k in rows:
        k.place = PLACES.get(k.loc_id, f"Location {k.loc_id}")
    ranked = [k for k in rows if k.position]
    used = set(UbersuggestLink.objects.exclude(site=site).values_list("project_id", flat=True))
    return render(request, "core/site_keywords.html", {
        "site": site, "acct": acct, "link": link, "rows": rows, "ranked": len(ranked),
        "top3": sum(k.position <= 3 for k in ranked), "top10": sum(k.position <= 10 for k in ranked),
        "missing": sum(k.state == TrackedKeyword.NOT_RANKED for k in rows),
        "unsettled": sum(k.state in (TrackedKeyword.UNSETTLED, TrackedKeyword.PENDING) for k in rows),
        "one_place": PLACES.get(next(iter(places)), "") if len(places) == 1 else "", "many_places": len(places) > 1,
        "projects": [p for p in (acct.projects if acct else []) if p["id"] not in used],
        "phrase": phrase, "found": found, "problem": problem})


@login_required
def keywords_home(request):
    """Rankings for every site, and what moved since the check before."""
    rows, moves = {}, []
    for k in TrackedKeyword.objects.select_related("site__client"):
        r = rows.setdefault(k.site_id, {"site": k.site, "total": 0, "top3": 0, "top10": 0, "was10": 0, "missing": 0, "up": 0, "down": 0})
        r["total"] += 1
        r["top3"] += bool(k.position and k.position <= 3)
        r["top10"] += bool(k.position and k.position <= 10)
        r["was10"] += bool(k.previous and k.previous <= 10)
        r["missing"] += k.state == TrackedKeyword.NOT_RANKED
        step = 101 - k.position if k.entered else k.previous - 101 if k.dropped_out else k.change or 0
        r["up"] += step > 0
        r["down"] += step < 0
        if step:
            moves.append((step, k))
    for r in rows.values():
        r["d10"] = r["top10"] - r["was10"]
    near = lambda m: (min(m[1].position or 101, m[1].previous or 101) > 20, -abs(m[0]))  # noqa: E731  first-page moves matter most
    return render(request, "core/keywords_home.html", {
        "rows": sorted(rows.values(), key=lambda r: r["site"].name.lower()), "acct": ubersuggest.account(),
        "won": [k for s, k in sorted((m for m in moves if m[0] > 0), key=near)[:10]],
        "lost": [k for s, k in sorted((m for m in moves if m[0] < 0), key=near)[:10]]})


@login_required
def site_links(request, site_id):
    from . import backlinks
    site = get_object_or_404(Site, id=site_id)
    link = UbersuggestLink.objects.filter(site=site).first()
    if request.method == "POST" and link:
        sync_site_links.delay(link.id)
        messages.success(request, "Reading the links again. Give it a few minutes.")
        return redirect("site_links", site_id=site.id)
    p = ubersuggest.project(link) if link else None
    return render(request, "core/site_links.html", {
        "site": site, "acct": ubersuggest.account(), "link": link, "d": link.links if link else {}, "rivals": (p or {}).get("competitors") or [],
        "waiting": site.fixes.filter(kind=Fix.INTERNAL_LINK, status=Fix.PROPOSED).select_related("page"), "lonely": backlinks.lonely_pages(site)})
