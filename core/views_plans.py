"""Marketing plans: reusable templates, and each client's own plan (started from a template or from scratch)."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from . import areas, plans, security
from .models import PERIODS, TIERS, Client, PlanTemplate
from .views_settings import staff_required


def _people():
    return list(User.objects.filter(is_active=True).order_by("first_name", "username"))


def _people_ids():
    return set(User.objects.filter(is_active=True).values_list("id", flat=True))


def _cents(raw):
    s = (raw or "").replace("$", "").replace(",", "").strip()
    if not s:
        return 0
    try:
        v = round(float(s) * 100)
    except ValueError:
        return None
    return v if 0 <= v <= 10_000_000 else None


def _editor_ctx(selected_areas):
    return {
        "all_areas": areas.AREAS, "selected_areas": selected_areas, "periods": PERIODS, "tiers": TIERS,
        "people": _people(), "suggestions": sorted({s for v in plans.SUGGESTIONS.values() for s in v}),
    }


@login_required
@staff_required
def plan_templates(request):
    if request.method == "POST":
        name = " ".join(request.POST.get("name", "").split())[:120]
        if not name:
            messages.error(request, "Give the plan a name.")
            return redirect("plan_templates")
        try:
            t = PlanTemplate.objects.create(name=name)
        except IntegrityError:
            messages.error(request, f"There's already a plan called {name}.")
            return redirect("plan_templates")
        messages.success(request, f"Made {name}. Now say what it includes.")
        return redirect("plan_template_edit", template_id=t.id)
    items = list(PlanTemplate.objects.filter(active=True))
    for t in items:
        t.area_labels = ", ".join(areas.BY_KEY[k].label for k in t.areas if k in areas.BY_KEY)
        t.lines = [plans.describe(c) for c in t.commitments]
        t.in_use = t.clients.count()
    return render(request, "core/plan_templates.html", {"items": items})


@login_required
@staff_required
def plan_template_edit(request, template_id):
    t = get_object_or_404(PlanTemplate, id=template_id, active=True)
    if request.method == "POST":
        if request.POST.get("do") == "remove":
            t.active = False
            t.save(update_fields=["active"])
            messages.success(request, f"Removed {t.name}. Clients using it keep their own copy.")
            return redirect("plan_templates")
        name = " ".join(request.POST.get("name", "").split())[:120]
        price = _cents(request.POST.get("price"))
        if not name or price is None:
            messages.error(request, "Give the plan a name, and a price like 450 or 450.00 (or leave it empty).")
            return redirect("plan_template_edit", template_id=t.id)
        if PlanTemplate.objects.filter(name=name).exclude(id=t.id).exists():
            messages.error(request, f"There's already a plan called {name}.")
            return redirect("plan_template_edit", template_id=t.id)
        t.name, t.price_cents = name, price
        t.description = request.POST.get("description", "").strip()[:400]
        t.areas = areas.clean_selection(request.POST.getlist("areas"))
        tier = request.POST.get("tier")
        t.seo_tier = tier if tier in dict(TIERS) else t.seo_tier
        t.commitments = plans.clean_commitments(plans.rows_from_post(request.POST), _people_ids())
        t.save()
        messages.success(request, f"Saved {t.name}. Clients already on it keep their own copy; apply it again to update one.")
        return redirect("plan_template_edit", template_id=t.id)
    return render(request, "core/plan_template_edit.html", {"t": t, **_editor_ctx(t.areas),
                                                             "commitments": t.commitments})


@login_required
@staff_required
def client_plan(request, client_id):
    client = get_object_or_404(Client.objects.prefetch_related("sites"), id=client_id)
    plan = plans.plan_for(client)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "apply":
            t = get_object_or_404(PlanTemplate, id=request.POST.get("template"), active=True)
            note = plans.apply_template(client, t, request.user.get_username())
            security.action(request, f"Plan for {client.name}: applied {t.name}")
            messages.success(request, f"{client.name} is on {t.name}. This month's checklists now include it.{note}")
        elif do == "save":
            plan.name = " ".join(request.POST.get("name", "").split())[:120]
            plan.notes = request.POST.get("notes", "").strip()[:4000]
            plan.commitments = plans.clean_commitments(plans.rows_from_post(request.POST), _people_ids())
            plan.updated_by = request.user.get_username()
            plan.save()
            chosen = areas.clean_selection(request.POST.getlist("areas"))
            if chosen != client.areas:
                client.areas = chosen
                client.save(update_fields=["areas"])
            tier = request.POST.get("tier")
            if tier in dict(TIERS) and client.main and client.main.seo_tier != tier:
                from .views_clients import set_client_tier
                set_client_tier(client, tier)
            plans.sync_client(client)
            security.action(request, f"Plan for {client.name}: saved")
            messages.success(request, f"Saved {client.name}'s plan. This month's checklists match it now.")
        return redirect(reverse("client_plan", args=[client.id]))

    live = areas.live_keys()
    price = None
    if request.user.is_superuser:
        from billing.compute import agency_billing, money
        from billing.models import AgencyBilling, ClientBilling
        ab = agency_billing(client.agency)
        if ab and ab.mode == AgencyBilling.PARTNER:
            price = f"Billed through {client.agency.name} at wholesale"
        else:
            cb = ClientBilling.objects.filter(client=client).first()
            price = f"{money(cb.price_cents)} a month" if cb and cb.price_cents else "No price set yet"
    for c in plan.commitments:
        c["area_on"] = c["area"] in live and c["area"] in client.areas
    return render(request, "core/client_plan.html", {
        "client": client, "plan": plan, "site": client.main, "commitments": plan.commitments,
        "templates": PlanTemplate.objects.filter(active=True), "price": price, "live": live,
        "tier": client.main.seo_tier if client.main else "essentials", **_editor_ctx(client.areas),
    })
