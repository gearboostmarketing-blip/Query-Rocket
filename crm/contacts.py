"""The contact book: everyone who called, texted, filled in a form or bought, tagged by client and where they came from,
ready to take out as a spreadsheet or a list of emails."""
import csv
import re

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import security
from core.models import Client, Site
from data.models import Person
from data.sources import MEDIUM_LABELS

from .models import ContactExport, ContactTag, Lead

CAME_FROM = {**MEDIUM_LABELS, "offline": "Referral or offline", "phone": "Phone"}
NO, YES, NONE = "Unsubscribed", "Can be emailed", "No email yet"
PER_PAGE = 100


def _scope(site_id):
    """(site, clients) this book covers: one client, or every client that has leads."""
    if site_id:
        site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
        if not site.client_id:
            raise Http404
        return site.client_main, [site.client]
    return None, [c for c in Client.objects.all() if c.is_us or "crm" in (c.areas or [])]


def people(clients):
    from mailrocket.models import Subscription
    return (Person.objects.filter(client__in=clients).exclude(email_enc="", phone_enc="").select_related("client").prefetch_related(
        "contact_tags", Prefetch("leads", Lead.objects.order_by("-created_at")),
        Prefetch("subscriptions", Subscription.objects.only("person_id", "status"))).order_by("-last_seen"))


def phone_text(raw):
    d = re.sub(r"\D", "", raw or "")
    if len(d) == 11 and d[0] == "1":
        d = d[1:]
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" if len(d) == 10 else (raw or "")


def came_from(p):
    lead = next(iter(p.leads.all()), None)
    medium = p.first_medium or (lead.medium if lead else "")
    source = p.first_source or (lead.source if lead else "")
    return CAME_FROM.get(medium) or source or medium.capitalize() or "Unknown", source


def row(p):
    leads = list(p.leads.all())
    last, email = leads[0] if leads else None, p.email
    off = p.emails_off or p.do_not_sell or any(s.status != "subscribed" for s in p.subscriptions.all())
    where, source = came_from(p)
    return {"id": p.id, "person": p, "name": p.name or email or phone_text(p.phone), "email": email, "phone": phone_text(p.phone),
            "client": p.client.name, "from": where, "source": source, "tags": [t.name for t in p.contact_tags.all()],
            "stage": last.get_stage_display() if last else "", "stage_key": last.stage if last else "", "lead": last,
            "value": sum(x.value_cents for x in leads if x.stage == Lead.WON), "wanted": last.summary if last else "",
            "mail": NONE if not email else NO if off else YES}


def rows(qs):
    return [row(p) for p in qs]


def _filtered(request, clients, data):
    """The people a set of filters shows. Names, emails and phones are stored encrypted, so words are matched here, not in the database."""
    qs = people(clients)
    if (data.get("client") or "").isdigit():
        qs = qs.filter(client_id=data["client"])
    if data.get("tag"):
        qs = qs.filter(contact_tags__name=data["tag"])
    out, q = rows(qs), (data.get("q") or "").strip().lower()
    digits = re.sub(r"\D", "", q)
    if data.get("from"):
        out = [r for r in out if r["from"] == data["from"]]
    if data.get("stage"):
        out = [r for r in out if r["stage_key"] == data["stage"]]
    if q:
        out = [r for r in out if q in f"{r['name']} {r['email']} {r['wanted']}".lower() or (len(digits) >= 4 and digits in re.sub(r"\D", "", r["phone"]))]
    return out


FILTERS = ("q", "client", "from", "stage", "tag")


@login_required
def book(request, site_id=None):
    site, clients = _scope(site_id)
    everyone = people(clients)
    if request.method == "POST":  # put a tag on, or take it off, the people picked
        name = " ".join(request.POST.get("name", "").split())[:40]
        picked = list(Person.objects.filter(client__in=clients, id__in=[i for i in request.POST.getlist("pick") if i.isdigit()]))
        from django.contrib import messages
        if not name or not picked:
            messages.error(request, "Pick some people and type a tag.")
        elif request.POST.get("do") == "untag":
            ContactTag.objects.filter(person__in=picked, name__iexact=name).delete()
            messages.success(request, f"Took “{name}” off {len(picked)}.")
        else:
            known = ContactTag.objects.filter(person__client__in=clients, name__iexact=name).values_list("name", flat=True).first()
            ContactTag.objects.bulk_create([ContactTag(person=p, name=known or name) for p in picked], ignore_conflicts=True)
            messages.success(request, f"Tagged {len(picked)} “{known or name}”.")
        return redirect(request.get_full_path())
    f = {k: request.GET.get(k, "") for k in FILTERS}
    found = _filtered(request, clients, f)
    query = request.GET.copy()
    query.pop("p", None)
    return render(request, "crm/contacts.html", {
        "site": site, "client": clients[0] if site else None, "page": Paginator(found, PER_PAGE).get_page(request.GET.get("p")), "f": f,
        "total": everyone.count(), "shown": len(found), "mailable": sum(r["mail"] == YES for r in found), "query": query.urlencode(),
        "clients": sorted(clients, key=lambda c: c.name), "stages": Lead.STAGES, "froms": sorted({came_from(p)[0] for p in everyone}),
        "tags": sorted(set(ContactTag.objects.filter(person__client__in=clients).values_list("name", flat=True)), key=str.lower)})


def log_export(request, client, what, n):
    ContactExport.objects.create(by=request.user, client=client, what=what, people=n)
    security.action(request, f"Took out {n} contacts ({what}){' for ' + client.name if client else ''}")


@login_required
@require_POST
def take(request, site_id=None):
    """A spreadsheet, or the emails of everyone who can be emailed: the people picked, or everyone the filters show."""
    site, clients = _scope(site_id)
    found = _filtered(request, clients, request.POST)
    picked = {int(i) for i in request.POST.getlist("pick") if i.isdigit()}
    if picked:
        found = [r for r in found if r["id"] in picked]
    client = clients[0] if site else None
    if request.POST.get("what") == "emails":
        seen = list(dict.fromkeys(r["email"] for r in found if r["mail"] == YES))
        log_export(request, client, "emails", len(seen))
        return JsonResponse({"emails": seen})
    log_export(request, client, "spreadsheet", len(found))
    return spreadsheet(found)


def _cell(v):
    """Spreadsheet programs run cells that start like a formula. People type names, so those are made plain text."""
    v = str(v or "").replace("\r", " ").strip()
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t") else v


def spreadsheet(found):
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="contacts-{timezone.localdate():%Y-%m-%d}.csv"'
    resp["Cache-Control"] = "no-store"
    resp.write("\ufeff")  # so Excel reads accents correctly
    w = csv.writer(resp)
    w.writerow(["First name", "Last name", "Email", "Phone", "Client", "Came from", "Source", "Campaign", "Tags", "Stage", "What they wanted",
                "Won value", "First seen", "Last seen", "Email status"])
    for r in found:
        p, name = r["person"], (r["person"].name or "").split(" ", 1)
        w.writerow([_cell(x) for x in (
            name[0], name[1] if len(name) > 1 else "", r["email"], r["phone"], r["client"], r["from"], r["source"], p.first_campaign,
            ", ".join(r["tags"]), r["stage"], r["wanted"], f"{r['value'] / 100:.2f}" if r["value"] else "",
            timezone.localtime(p.first_seen).date(), timezone.localtime(p.last_seen).date(), r["mail"])])
    return resp
