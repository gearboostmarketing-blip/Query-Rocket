"""Agencies and clients: GearBoost's own clients and partner agencies' (white label), each client with one or more
sites. Worked in one dashboard; a client's plan, checklist and report are one, its sites are fixed one by one."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render

from . import checklists
from .models import TIERS, Agency, Client, Site
from .views_settings import staff_required


def set_client_tier(client, tier):
    """One SEO plan per client: every site follows it, and this month's checklists match straight away."""
    for site in client.sites.all():
        if site.seo_tier != tier:
            site.seo_tier = tier
            site.save(update_fields=["seo_tier"])
            checklists.sync_tier(site)


@login_required
@staff_required
def clients(request):
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "add_agency":
            name = " ".join(request.POST.get("name", "").split())[:200]
            if not name:
                messages.error(request, "Give the agency a name.")
            elif Agency.objects.filter(name=name).exists():
                messages.error(request, f"{name} is already an agency.")
            else:
                Agency.objects.create(name=name)
                messages.success(request, f"Added {name}. Move its clients under it below.")
        elif do == "rename_agency":
            agency = get_object_or_404(Agency, id=request.POST.get("agency"))
            name = " ".join(request.POST.get("name", "").split())[:200]
            try:
                if name:
                    agency.name = name
                    agency.save(update_fields=["name"])
                    messages.success(request, f"Renamed to {name}.")
            except IntegrityError:
                messages.error(request, f"{name} is already an agency.")
        elif do == "delete_agency":
            agency = get_object_or_404(Agency, id=request.POST.get("agency"))
            if agency.clients.exists():
                messages.error(request, f"Move {agency.name}'s clients first.")
            else:
                agency.delete()
                messages.success(request, f"Removed {agency.name}.")
        elif do == "client":
            client = get_object_or_404(Client, id=request.POST.get("client"))
            name = " ".join(request.POST.get("name", "").split())[:200]
            if name and name != client.name:
                if Client.objects.filter(name=name).exclude(id=client.id).exists():
                    messages.error(request, f"Another client is already called {name}.")
                    return redirect("clients")
                client.name = name
            aid = request.POST.get("agency") or None
            client.agency = Agency.objects.filter(id=aid).first() if aid else None
            mid = request.POST.get("main_site")
            main_changed = bool(mid and client.sites.filter(id=mid).exists() and client.main and client.main.id != int(mid))
            if mid and client.sites.filter(id=mid).exists():
                client.main_site_id = int(mid)
            client.save()
            if main_changed:  # business-wide tasks move to the new main site
                for site in client.sites.all():
                    checklists.sync_tier(site)
            tier = request.POST.get("tier")
            if tier in dict(TIERS):
                set_client_tier(client, tier)
            messages.success(request, f"Saved {client.name}.")
        return redirect("clients")

    groups = []
    all_clients = list(Client.objects.select_related("agency").prefetch_related("sites").order_by("name"))
    for agency in [*Agency.objects.all(), None]:
        rows = [c for c in all_clients if (c.agency_id == (agency.id if agency else None))]
        if agency or rows:
            groups.append({"agency": agency, "clients": rows})
    return render(request, "core/clients.html", {
        "groups": groups, "agencies": Agency.objects.all(), "tiers": TIERS,
        "site_count": Site.objects.count(),
    })
