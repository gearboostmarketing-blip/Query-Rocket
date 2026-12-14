"""Monthly technical SEO checklists: one per site, from an agency template you can edit."""
from collections import OrderedDict
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import checklists
from .models import TIERS, ChecklistEntry, ChecklistTemplateItem, Site, SiteChecklist
from .views_settings import staff_required

CATEGORY_LABELS = dict(ChecklistTemplateItem.CATEGORIES)


def _people():
    return User.objects.filter(is_active=True).order_by("first_name", "username")


def _grouped(entries):
    groups = OrderedDict((k, []) for k, _ in ChecklistTemplateItem.CATEGORIES)
    for e in entries:
        groups.setdefault(e.category, []).append(e)
    return [{"key": k, "label": CATEGORY_LABELS.get(k, k), "items": v} for k, v in groups.items() if v]


@login_required
def site_checklist(request, site_id):
    """One checklist per client. A client with several sites shows all their tasks here, on its main site,
    each tagged with its site; business-wide tasks (local, off-page, content, reporting) appear once."""
    site = get_object_or_404(Site, id=site_id)
    if not site.is_client_main:
        main = site.client_main
        return redirect(f"/sites/{main.id}/checklist/" + (f"?m={request.GET['m']}" if request.GET.get("m") else ""))
    current = checklists.month_start()
    month = current
    raw = request.GET.get("m", "")
    if raw:
        try:
            y, m = (int(x) for x in raw.split("-"))
            month = date(y, m, 1)
        except ValueError:
            month = current
    sites = site.client_sites
    multi = len(sites) > 1
    lists, entries = [], []
    for s in sites:
        cl_s = checklists.for_month(s, month, create=month == current)
        if not cl_s:
            continue
        lists.append(cl_s)
        status = checklists.refresh(s, cl_s)
        for e in cl_s.entries.select_related("assignee", "done_by"):
            e.auto_status = status.get(e.id)
            e.href = checklists.link_for(s, e.link) if e.link else ""
            e.external = e.href.startswith("http")
            e.site_label = s.domain if multi else ""
            entries.append(e)
    entries.sort(key=lambda e: (e.order, e.site_label != site.domain, e.site_label, e.id))
    cl = next((c for c in lists if c.site_id == site.id), lists[0] if lists else None)
    history = list(SiteChecklist.objects.filter(site=site).exclude(month=current).values_list("month", flat=True)[:12])
    ap = getattr(site, "autopilot", None)
    return render(request, "core/checklist.html", {
        "site": site, "cl": cl, "month": month, "is_current": month == current, "history": history,
        "groups": _grouped(entries), "progress": checklists.combined_progress(lists) if lists else None,
        "people": _people(), "autopilot_on": bool(ap and ap.enabled), "tiers": TIERS,
        "client_sites": sites if multi else [],
    })


@login_required
@staff_required
@require_POST
def site_set_tier(request, site_id):
    """Set the client's SEO plan. This month's list follows straight away; ticked tasks stay as a record."""
    site = get_object_or_404(Site, id=site_id)
    tier = request.POST.get("tier", "")
    if tier not in dict(TIERS):
        raise Http404
    if tier != site.seo_tier:
        from .views_clients import set_client_tier
        if site.client_id:
            set_client_tier(site.client, tier)  # one plan per client: all its sites follow
        else:
            site.seo_tier = tier
            site.save(update_fields=["seo_tier"])
            checklists.sync_tier(site)
        who = site.client.name if site.client_id else site.name
        messages.success(request, f"{who} is on {dict(TIERS)[tier]}. This month's checklist now matches.")
    return redirect("site_checklist", site_id=site.client_main.id)


@login_required
@require_POST
def checklist_action(request, entry_id):
    e = get_object_or_404(ChecklistEntry.objects.select_related("checklist__site"), id=entry_id)
    do = request.POST.get("do")
    if do == "toggle":
        if e.done_at:
            e.done_at, e.done_by, e.done_auto = None, None, False
        else:
            e.done_at, e.done_by, e.done_auto = timezone.now(), request.user, False
        e.save(update_fields=["done_at", "done_by", "done_auto"])
        messages.success(request, f"{'Done' if e.done_at else 'Reopened'}: {e.title}")
    elif do == "assign":
        uid = request.POST.get("assignee") or None
        e.assignee = get_object_or_404(User, id=uid, is_active=True) if uid else None
        e.save(update_fields=["assignee"])
        messages.success(request, f"{e.title}: {'assigned to ' + (e.assignee.first_name or e.assignee.username) if e.assignee else 'unassigned'}.")
    else:
        raise Http404
    back = request.POST.get("next", "")
    if back.startswith("/") and not back.startswith("//"):
        return redirect(back)
    return redirect("site_checklist", site_id=e.checklist.site.client_main.id)


@login_required
def checklists_home(request):
    month = checklists.month_start()
    rows = []
    for site in Site.objects.select_related("client").order_by("name"):
        cl = checklists.for_month(site, month)
        checklists.refresh(site, cl)
        if not site.is_client_main:
            continue  # its tasks show on the client's main site
        sites = site.client_sites
        lists = [checklists.for_month(s, month) for s in sites]
        rows.append({"site": site, "progress": checklists.combined_progress(lists), "n_sites": len(sites),
                     "name": site.client.name if site.client_id else site.name})
    mine = list(ChecklistEntry.objects.filter(checklist__month=month, assignee=request.user, done_at=None)
                .select_related("checklist__site").order_by("checklist__site__name", "order"))
    for e in mine:
        e.href = checklists.link_for(e.checklist.site, e.link) if e.link else ""
        e.external = e.href.startswith("http")
    return render(request, "core/checklists_home.html", {"rows": rows, "mine": mine, "month": month})


@login_required
@staff_required
def checklist_template(request):
    if request.method == "POST":
        do = request.POST.get("do")
        if do in ("save", "add"):
            item = get_object_or_404(ChecklistTemplateItem, id=request.POST.get("id")) if do == "save" else ChecklistTemplateItem()
            title = request.POST.get("title", "").strip()
            if not title:
                messages.error(request, "Give the item a title.")
                return redirect("checklist_template")
            item.title = title[:200]
            item.help = request.POST.get("help", "").strip()[:400]
            item.category = request.POST.get("category") if request.POST.get("category") in CATEGORY_LABELS else "technical"
            item.tier = request.POST.get("tier") if request.POST.get("tier") in dict(TIERS) else "essentials"
            auto = request.POST.get("auto_check", "")
            item.auto_check = auto if auto in dict(ChecklistTemplateItem.AUTO_CHECKS) else ""
            link = request.POST.get("link", "")
            item.link = link if link in dict(ChecklistTemplateItem.LINKS) else ""
            uid = request.POST.get("default_assignee") or None
            item.default_assignee = User.objects.filter(id=uid, is_active=True).first() if uid else None
            try:
                item.order = max(0, min(32000, int(request.POST.get("order") or item.order)))
            except ValueError:
                pass
            if do == "add" and not request.POST.get("order"):
                last = ChecklistTemplateItem.objects.order_by("-order").first()
                item.order = (last.order + 10) if last else 10
            item.active = True
            item.save()
            if do == "add":
                checklists.add_template_item_to_current(item)
                messages.success(request, f"Added “{item.title}”. It's on this month's lists too.")
            else:
                messages.success(request, f"Saved “{item.title}”. Changes show from next month's lists.")
        elif do == "remove":
            item = get_object_or_404(ChecklistTemplateItem, id=request.POST.get("id"))
            item.active = False
            item.save(update_fields=["active"])
            ChecklistEntry.objects.filter(template=item, checklist__month=checklists.month_start(), done_at=None).delete()
            messages.success(request, f"Removed “{item.title}”. Past months keep their record.")
        return redirect("checklist_template")
    items = list(ChecklistTemplateItem.objects.filter(active=True).select_related("default_assignee"))
    by_tier = [{"key": k, "label": l, "items": [i for i in items if i.tier == k]} for k, l in TIERS]
    return render(request, "core/checklist_template.html", {
        "by_tier": by_tier,
        "categories": ChecklistTemplateItem.CATEGORIES[:8], "autos": ChecklistTemplateItem.AUTO_CHECKS, "people": _people(),
        "tiers": TIERS, "links": ChecklistTemplateItem.LINKS,
    })
