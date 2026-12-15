"""Monthly technical SEO checklists: one per site, from an agency template you can edit."""
from collections import OrderedDict
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import areas, checklists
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


def _area_or_403(request, area):
    """None when this person may see the area's checklist, else the refusal page."""
    if area in areas.user_keys(request.user):
        return None
    return render(request, "core/no_access.html", {"area": areas.BY_KEY.get(area)}, status=403)


@login_required
def site_checklist(request, site_id):
    """One checklist per client. A client with several sites shows all their tasks here, on its main site,
    each tagged with its site; business-wide tasks (local, off-page, content, reporting) appear once."""
    site = get_object_or_404(Site, id=site_id)
    area = areas.checklist_area(request)
    denied = _area_or_403(request, area)
    if denied:
        return denied
    if not site.is_client_main:
        main = site.client_main
        q = "&".join(f"{k}={request.GET[k]}" for k in ("m", "area") if request.GET.get(k))
        return redirect(f"/sites/{main.id}/checklist/" + (f"?{q}" if q else ""))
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
        for e in cl_s.entries.filter(area=area).select_related("assignee", "done_by"):
            e.auto_status = status.get(e.id)
            e.href = checklists.link_for(s, e.link) if e.link else ""
            e.external = e.href.startswith("http")
            e.site_label = s.domain if multi else ""
            entries.append(e)
    entries.sort(key=lambda e: (e.order, e.site_label != site.domain, e.site_label, e.id))
    cl = next((c for c in lists if c.site_id == site.id), lists[0] if lists else None)
    history = list(SiteChecklist.objects.filter(site=site).exclude(month=current).values_list("month", flat=True)[:12])
    ap = getattr(site, "autopilot", None)
    done = sum(1 for e in entries if e.done_at)
    prog = {"total": len(entries), "done": done, "pct": round(100 * done / len(entries)) if entries else 0}
    closeout = checklists.closeout_status(site.client, month) if site.client_id and lists else None
    return render(request, "core/checklist.html", {
        "site": site, "cl": cl, "month": month, "is_current": month == current, "history": history,
        "groups": _grouped(entries), "progress": prog if lists else None,
        "area": areas.BY_KEY[area], "area_q": f"&area={area}" if area != "seo" else "",
        "closeout": closeout, "bill_min": checklists.BILL_MIN_PCT,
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
    denied = _area_or_403(request, e.area)
    if denied:
        return denied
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
    return redirect(reverse("site_checklist", args=[e.checklist.site.client_main.id]) + (f"?area={e.area}" if e.area != "seo" else ""))


@login_required
def checklists_home(request):
    month = checklists.month_start()
    mine_areas = areas.user_keys(request.user)
    rows = []
    for site in Site.objects.select_related("client").order_by("name"):
        cl = checklists.for_month(site, month)
        checklists.refresh(site, cl)
        if not site.is_client_main:
            continue  # its tasks show on the client's main site
        sites = site.client_sites
        lists = [checklists.for_month(s, month) for s in sites]
        ents = ChecklistEntry.objects.filter(checklist__in=lists, area__in=mine_areas)
        by_area = []
        for key in [a.key for a in areas.AREAS if a.key in mine_areas]:
            tot = sum(1 for e in ents if e.area == key)
            if tot:
                dn = sum(1 for e in ents if e.area == key and e.done_at)
                by_area.append({"key": key, "label": areas.BY_KEY[key].label, "total": tot, "done": dn,
                                "pct": round(100 * dn / tot)})
        total = sum(a["total"] for a in by_area)
        done = sum(a["done"] for a in by_area)
        rows.append({"site": site, "progress": {"total": total, "done": done, "pct": round(100 * done / total) if total else 0},
                     "by_area": by_area if len(by_area) > 1 else [], "n_sites": len(sites),
                     "name": site.client.name if site.client_id else site.name})
    mine = list(ChecklistEntry.objects.filter(checklist__month=month, assignee=request.user, done_at=None, area__in=mine_areas)
                .select_related("checklist__site").order_by("checklist__site__name", "order"))
    for e in mine:
        e.href = checklists.link_for(e.checklist.site, e.link) if e.link else ""
        e.external = e.href.startswith("http")
    return render(request, "core/checklists_home.html", {"rows": rows, "mine": mine, "month": month})


@login_required
@staff_required
def checklist_template(request):
    mine = areas.user_keys(request.user)
    area = areas.checklist_area(request)
    denied = _area_or_403(request, area)
    if denied:
        return denied
    back = reverse("checklist_template") + (f"?area={area}" if area != "seo" else "")
    if request.method == "POST":
        do = request.POST.get("do")
        if do in ("save", "add"):
            item = get_object_or_404(ChecklistTemplateItem, id=request.POST.get("id"), area=area) if do == "save" else ChecklistTemplateItem()
            title = request.POST.get("title", "").strip()
            if not title:
                messages.error(request, "Give the item a title.")
                return redirect(back)
            item.title = title[:200]
            item.help = request.POST.get("help", "").strip()[:400]
            item.area = area
            item.category = request.POST.get("category") if request.POST.get("category") in CATEGORY_LABELS else ("technical" if area == "seo" else "general")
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
            item = get_object_or_404(ChecklistTemplateItem, id=request.POST.get("id"), area=area)
            item.active = False
            item.save(update_fields=["active"])
            ChecklistEntry.objects.filter(template=item, checklist__month=checklists.month_start(), done_at=None).delete()
            messages.success(request, f"Removed “{item.title}”. Past months keep their record.")
        return redirect(back)
    items = list(ChecklistTemplateItem.objects.filter(active=True, area=area).select_related("default_assignee"))
    by_tier = [{"key": k, "label": l, "items": [i for i in items if i.tier == k]} for k, l in TIERS]
    if area != "seo":  # plans' tiers are an SEO idea; other areas list everything together
        by_tier = [{"key": "essentials", "label": "Every client with " + areas.BY_KEY[area].label, "items": items}]
    return render(request, "core/checklist_template.html", {
        "by_tier": by_tier, "area": areas.BY_KEY[area],
        "area_tabs": [a for a in areas.AREAS if a.key in mine],
        "categories": ChecklistTemplateItem.CATEGORIES[:8] if area == "seo" else [("general", "General"), ("plan", "This month's plan")], "autos": ChecklistTemplateItem.AUTO_CHECKS, "people": _people(),
        "tiers": TIERS, "links": ChecklistTemplateItem.LINKS,
    })


@login_required
@staff_required
@require_POST
def checklist_closeout(request, site_id):
    """Close out (or reopen) a client's month. Billing charges only closed-out months that are 75%+ done."""
    from . import security
    site = get_object_or_404(Site, id=site_id)
    if not site.client_id:
        raise Http404
    try:
        y, m = (int(x) for x in request.POST.get("month", "").split("-")[:2])
        month = date(y, m, 1)
    except ValueError:
        raise Http404
    if month > checklists.month_start():
        raise Http404
    client = site.client
    if request.POST.get("do") == "reopen":
        checklists.reopen(client, month)
        security.action(request, f"Reopened {client.name} {month:%b %Y}")
        messages.success(request, f"Reopened {month:%B} for {client.name}.")
    else:
        row = checklists.close_out(client, month, request.user)
        security.action(request, f"Closed out {client.name} {month:%b %Y} at {row.pct_at_close}%")
        if row.pct_at_close < checklists.BILL_MIN_PCT:
            messages.warning(request, f"Closed out {month:%B} at {row.pct_at_close}%. It won't be billed until "
                                      f"{checklists.BILL_MIN_PCT}% of the tasks are done.")
        else:
            messages.success(request, f"Closed out {month:%B} for {client.name} at {row.pct_at_close}%. Ready to bill.")
    back = request.POST.get("next", "")
    if back.startswith("/") and not back.startswith("//"):
        return redirect(back)
    return redirect("site_checklist", site_id=site.client_main.id)
