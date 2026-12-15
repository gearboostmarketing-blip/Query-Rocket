from datetime import datetime, time, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db.models import Avg, Count, Q, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import conf, security
from core.crypto import encrypt
from core.models import AppSettings, Client, Site
from core.views_settings import staff_required
from data import sources
from data.ingest import find_or_create_person
from data.models import Event

from . import leads, twilio
from .models import Activity, Call, Lead, PhoneSettings, Task, TrackingNumber


def _client(site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    if not site.client_id:
        raise Http404
    return site.client_main, site.client


def _people():
    return User.objects.filter(is_active=True).order_by("first_name", "username")


def _cents(raw):
    s = (raw or "").replace("$", "").replace(",", "").strip()
    if not s:
        return 0
    try:
        return max(0, min(100_000_000, round(float(s) * 100)))
    except ValueError:
        return None


def _due_items(clients, now):
    """Everything that needs a person now: leads waiting or due a follow-up, and tasks due today or earlier."""
    items = []
    for lead in (Lead.objects.filter(client__in=clients, stage__in=Lead.OPEN)
                 .select_related("person", "client", "owner").prefetch_related("calls")):
        what = leads.next_action(lead, now)
        if what:
            waiting = lead.stage == Lead.NEW and not lead.first_response_at
            items.append({"kind": "lead", "lead": lead, "what": what, "waiting": waiting,
                          "minutes": leads.wait_minutes(lead, now) if waiting else None,
                          "sort": (0 if waiting else 1, lead.created_at)})
    end = timezone.make_aware(datetime.combine(timezone.localdate(), time.max))
    for t in Task.objects.filter(client__in=clients, done_at=None, due_at__lte=end).select_related("lead", "person", "client", "assignee"):
        items.append({"kind": "task", "task": t, "what": t.title, "overdue": t.due_at < now, "sort": (2, t.due_at)})
    items.sort(key=lambda i: i["sort"])
    return items


@login_required
def today(request, site_id=None):
    now = timezone.now()
    site = client = None
    if site_id:
        site, client = _client(site_id)
        clients = [client]
    else:
        clients = [c for c in Client.objects.all() if "crm" in (c.areas or [])]
    items = _due_items(clients, now)
    if request.GET.get("mine") == "1":
        items = [i for i in items if (i["kind"] == "lead" and i["lead"].owner_id in (None, request.user.id))
                 or (i["kind"] == "task" and i["task"].assignee_id in (None, request.user.id))]
    return render(request, "crm/today.html", {"site": site, "client": client, "items": items, "all": not site_id,
                                              "waiting": sum(1 for i in items if i.get("waiting"))})


@login_required
def pipeline(request, site_id):
    site, client = _client(site_id)
    if request.method == "POST":  # quick add by hand
        name = " ".join(request.POST.get("name", "").split())[:200]
        phone, email = request.POST.get("phone", ""), request.POST.get("email", "")
        person = find_or_create_person(client, email=email, phone=phone, name=name, how="manual")
        if not person:
            messages.error(request, "Add a phone number or an email so the lead can be reached.")
            return redirect("crm:pipeline", site_id=site.id)
        lead, made = leads.ensure_lead(person, "manual", summary=request.POST.get("summary", ""),
                                       source=request.POST.get("source", "")[:80], medium="offline" if request.POST.get("source") else "")
        leads.log(person, Activity.NOTE, "Added by hand", lead=lead, by=request.user)
        messages.success(request, "Added." if made else f"{person} already had an open lead, so it's there.")
        return redirect("crm:lead", lead_id=lead.id)
    open_leads = list(Lead.objects.filter(client=client, stage__in=Lead.OPEN).select_related("person", "owner"))
    since = timezone.now() - timedelta(days=30)
    closed = list(Lead.objects.filter(client=client, stage__in=(Lead.WON, Lead.LOST), closed_at__gte=since).select_related("person"))
    cols = [{"key": k, "label": l, "leads": [x for x in open_leads + closed if x.stage == k]} for k, l in Lead.STAGES]
    for c in cols:
        c["total"] = sum(x.value_cents for x in c["leads"])
    month = timezone.localdate().replace(day=1)
    m_leads = Lead.objects.filter(client=client, created_at__date__gte=month)
    won = Lead.objects.filter(client=client, stage=Lead.WON, closed_at__date__gte=month)
    responded = [x.response_minutes for x in m_leads.exclude(first_response_at=None)]
    by_source = list(won.values("medium").annotate(n=Count("id"), v=Sum("value_cents")).order_by("-v"))
    for r in by_source:
        r["label"] = sources.MEDIUM_LABELS.get(r["medium"], r["medium"] or "Unknown")
    return render(request, "crm/pipeline.html", {
        "site": site, "client": client, "cols": cols, "stages": Lead.STAGES,
        "m_leads": m_leads.count(), "won_n": won.count(), "won_v": won.aggregate(v=Sum("value_cents"))["v"] or 0,
        "median_response": sorted(responded)[len(responded) // 2] if responded else None, "by_source": by_source,
    })


@login_required
def lead(request, lead_id):
    ld = get_object_or_404(Lead.objects.select_related("person", "client", "owner"), id=lead_id)
    p, client = ld.person, ld.client
    site = client.main
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "log":
            kind = request.POST.get("kind")
            if kind not in (Activity.NOTE, Activity.CALL_OUT, Activity.TEXT, Activity.EMAIL):
                raise Http404
            leads.log(p, kind, request.POST.get("body", "").strip(), lead=ld, by=request.user)
            if ld.stage == Lead.NEW and kind != Activity.NOTE:
                leads.set_stage(ld, Lead.CONTACTED, by=request.user)
            messages.success(request, "Logged.")
        elif do == "stage":
            value = _cents(request.POST.get("value")) if request.POST.get("value") not in (None, "") else None
            if leads.set_stage(ld, request.POST.get("stage"), by=request.user, value_cents=value,
                               lost_reason=request.POST.get("lost_reason", "")):
                messages.success(request, f"Moved to {ld.get_stage_display()}.")
            elif value is not None and value != ld.value_cents:
                ld.value_cents = value
                ld.save(update_fields=["value_cents"])
                messages.success(request, "Value saved.")
        elif do == "next":
            ld.next_step = request.POST.get("next_step", "").strip()[:200]
            raw = request.POST.get("next_step_at", "")
            try:
                ld.next_step_at = timezone.make_aware(datetime.fromisoformat(raw)) if raw else None
            except ValueError:
                ld.next_step_at = None
            uid = request.POST.get("owner") or None
            ld.owner = User.objects.filter(id=uid, is_active=True).first() if uid else None
            ld.save(update_fields=["next_step", "next_step_at", "owner"])
            messages.success(request, "Saved the next step.")
        elif do == "task":
            title = request.POST.get("title", "").strip()[:200]
            raw = request.POST.get("due", "")
            try:
                due = timezone.make_aware(datetime.fromisoformat(raw)) if raw else timezone.now()
            except ValueError:
                due = timezone.now()
            if title:
                uid = request.POST.get("assignee") or None
                Task.objects.create(client=client, person=p, lead=ld, title=title, due_at=due,
                                    assignee=User.objects.filter(id=uid, is_active=True).first() if uid else request.user)
                messages.success(request, "Task added.")
        elif do == "task_done":
            t = get_object_or_404(Task, id=request.POST.get("task"), client=client)
            t.done_at = None if t.done_at else timezone.now()
            t.save(update_fields=["done_at"])
            if t.done_at:
                leads.log(p, Activity.TASK, t.title, lead=ld, by=request.user)
        return redirect("crm:lead", lead_id=ld.id)

    # One timeline: what they did on the site, calls, and what the team did.
    timeline = [{"at": a.at, "kind": a.get_kind_display(), "body": a.body, "by": a.by, "team": a.by_id is not None}
                for a in p.crm_activity.select_related("by")[:200]]
    for e in Event.objects.filter(person=p).exclude(kind=Event.PAGEVIEW).exclude(kind__in=(Event.FORM, Event.ORDER))[:100]:
        timeline.append({"at": e.ts, "kind": e.get_kind_display(), "body": e.path, "by": None, "team": False})
    visits = Event.objects.filter(person=p, kind=Event.PAGEVIEW).values("session").annotate(n=Count("id")).order_by()
    for v in visits[:50]:
        first = Event.objects.filter(person=p, kind=Event.PAGEVIEW, session=v["session"]).order_by("ts").first()
        if first:
            src = sources.MEDIUM_LABELS.get(first.medium, first.medium) if first.medium else ""
            timeline.append({"at": first.ts, "kind": "Visited the site", "body": f"{v['n']} page{'s' if v['n'] != 1 else ''}" +
                             (f" · from {src}" if src else "") + f" · started on {first.path}", "by": None, "team": False})
    timeline.sort(key=lambda x: x["at"], reverse=True)
    return render(request, "crm/lead.html", {
        "site": site, "client": client, "lead": ld, "p": p, "brief": leads.briefing(ld), "next": leads.next_action(ld),
        "timeline": timeline, "tasks": ld.tasks.all(), "calls": ld.calls.select_related("tracking")[:20],
        "stages": Lead.STAGES, "lost_reasons": Lead.LOST_REASONS, "people": _people(),
        "other_leads": p.leads.exclude(id=ld.id)[:10],
    })


@login_required
def calls(request, site_id):
    site, client = _client(site_id)
    qs = Call.objects.filter(client=client).select_related("tracking", "person", "lead")[:200]
    month = timezone.localdate().replace(day=1)
    m = Call.objects.filter(client=client, started_at__date__gte=month)
    return render(request, "crm/calls.html", {
        "site": site, "client": client, "calls": qs, "m_total": m.count(),
        "m_missed": m.filter(status__in=("missed", "busy", "failed")).count(),
        "m_new": m.filter(first_time=True).count(),
        "by_source": m.values("tracking__source").annotate(n=Count("id")).order_by("-n"),
        "source_labels": dict(TrackingNumber.SOURCES),
    })


@login_required
def recording(request, call_id):
    call = get_object_or_404(Call, id=call_id)
    if not call.recording_sid:
        raise Http404
    try:
        audio = twilio.recording_audio(call.recording_sid)
    except twilio.TwilioError as exc:
        return HttpResponse(str(exc), status=502)
    resp = HttpResponse(audio, content_type="audio/mpeg")
    resp["Cache-Control"] = "private, no-store"
    return resp


@login_required
@staff_required
def setup(request, site_id):
    site, client = _client(site_id)
    ps, _ = PhoneSettings.objects.get_or_create(client=client)
    base = request.build_absolute_uri("/").rstrip("/")
    found = []
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "settings":
            fwd = twilio.e164(request.POST.get("forward_to", ""))
            if request.POST.get("forward_to") and not fwd:
                messages.error(request, "The forwarding number doesn't look like a phone number.")
                return redirect("crm:setup", site_id=site.id)
            ps.forward_to = fwd
            ps.business_number = twilio.e164(request.POST.get("business_number", ""))
            ps.record = request.POST.get("record") == "1"
            ps.greeting = request.POST.get("greeting", "").strip()[:300]
            try:
                ps.ring_seconds = max(10, min(60, int(request.POST.get("ring_seconds") or 20)))
            except ValueError:
                pass
            ps.text_back = request.POST.get("text_back") == "1"
            ps.text_back_message = request.POST.get("text_back_message", "").strip()[:300] or ps.text_back_message
            ps.swap_on_site = request.POST.get("swap_on_site") == "1"
            if request.user.is_superuser:
                ps.texting_registered = request.POST.get("texting_registered") == "1"
            ps.save()
            _push_numbers(client)
            messages.success(request, "Saved.")
        elif do == "twilio" and request.user.is_superuser:
            app = AppSettings.load()
            sid, token = request.POST.get("sid", "").strip(), request.POST.get("token", "").strip()
            if sid and not sid.startswith("AC"):
                messages.error(request, "The Account SID starts with AC.")
            else:
                if sid:
                    app.twilio_sid = sid
                if token:
                    app.twilio_token_enc = encrypt(token)
                app.save(update_fields=["twilio_sid", "twilio_token_enc"])
                conf.clear()
                security.action(request, "Calls: Twilio keys saved")
                messages.success(request, "Twilio connected.")
        elif do == "search" and request.user.is_superuser:
            try:
                found = twilio.search_numbers(area_code=request.POST.get("area_code", "")[:3],
                                              near_number=ps.forward_to if not request.POST.get("area_code") else "")
                if not found:
                    messages.info(request, "No numbers available there. Try a nearby area code.")
            except twilio.TwilioError as exc:
                messages.error(request, str(exc))
        elif do == "buy" and request.user.is_superuser:
            number, source = twilio.e164(request.POST.get("number", "")), request.POST.get("source", "")
            if not number or source not in dict(TrackingNumber.SOURCES):
                messages.error(request, "Pick a number and what it tracks.")
            elif TrackingNumber.objects.filter(client=client, source=source, active=True).exists() and source in TrackingNumber.WEB:
                messages.error(request, "This client already has a number for that source.")
            else:
                try:
                    bought = twilio.buy_number(number, base, f"{client.name} · {dict(TrackingNumber.SOURCES)[source]}")
                    TrackingNumber.objects.create(client=client, number=number, twilio_sid=bought.get("sid", ""), source=source,
                                                  label=request.POST.get("label", "")[:80])
                    security.action(request, f"Calls: bought {number} for {client.name} ({source})")
                    _push_numbers(client)
                    messages.success(request, f"Bought {twilio.pretty(number)} for {dict(TrackingNumber.SOURCES)[source]}.")
                except twilio.TwilioError as exc:
                    messages.error(request, str(exc))
        elif do == "existing" and request.user.is_superuser:
            number, source, sid = twilio.e164(request.POST.get("number", "")), request.POST.get("source", ""), request.POST.get("sid", "").strip()
            if not number or source not in dict(TrackingNumber.SOURCES) or not sid.startswith("PN"):
                messages.error(request, "Add the number, its SID (starts with PN) and what it tracks.")
            elif TrackingNumber.objects.filter(number=number).exists():
                messages.error(request, "That number is already in Query Rocket.")
            else:
                try:
                    twilio.point_number(sid, base)
                    TrackingNumber.objects.create(client=client, number=number, twilio_sid=sid, source=source)
                    _push_numbers(client)
                    messages.success(request, f"{twilio.pretty(number)} now rings through Query Rocket.")
                except twilio.TwilioError as exc:
                    messages.error(request, str(exc))
        elif do == "release" and request.user.is_superuser:
            tn = get_object_or_404(TrackingNumber, id=request.POST.get("number_id"), client=client)
            try:
                if tn.twilio_sid:
                    twilio.release_number(tn.twilio_sid)
                tn.active = False
                tn.save(update_fields=["active"])
                security.action(request, f"Calls: released {tn.number} for {client.name}")
                _push_numbers(client)
                messages.success(request, f"Released {twilio.pretty(tn.number)}. Twilio stops billing for it.")
            except twilio.TwilioError as exc:
                messages.error(request, str(exc))
        elif do == "portal_invite":
            from django.core.validators import validate_email
            from core import invites
            from core.models import ClientAccess
            email = request.POST.get("email", "").strip()
            try:
                validate_email(email)
            except Exception:
                messages.error(request, "Enter their email address.")
                return redirect("crm:setup", site_id=site.id)
            if User.objects.filter(email__iexact=email, is_staff=True).exists():
                messages.error(request, "That address belongs to someone on your team.")
                return redirect("crm:setup", site_id=site.id)
            inv, token = invites.create(email, request.POST.get("name", ""), is_staff=False, invited_by=request.user, areas=[])
            inv.client, inv.client_can_edit = client, request.POST.get("can_edit") == "1"
            inv.save(update_fields=["client", "client_can_edit"])
            url = invites.link(request, token)
            try:
                sent = invites.send(inv, url)
            except Exception:
                sent = False
            security.action(request, f"Lead Rocket: invited {email} to see {client.name}'s leads")
            if sent:
                messages.success(request, f"Invite sent to {email}. The link works once and expires in 7 days.")
            else:
                messages.info(request, f"Email isn't set up, so send this link to {email} yourself (works once, 7 days): {url}")
        elif do == "portal_edit":
            from core.models import ClientAccess
            acc = get_object_or_404(ClientAccess, id=request.POST.get("id"), client=client)
            acc.can_edit = request.POST.get("can_edit") == "1"
            acc.save(update_fields=["can_edit"])
        elif do == "portal_remove":
            from core.models import ClientAccess
            acc = get_object_or_404(ClientAccess.objects.select_related("user"), id=request.POST.get("id"), client=client)
            u = acc.user
            acc.delete()
            u.is_active = False
            u.save(update_fields=["is_active"])
            security.action(request, f"Lead Rocket: removed {u.username}'s access to {client.name}")
            messages.success(request, f"{u.get_full_name() or u.username} can no longer sign in.")
        if do != "search":
            return redirect("crm:setup", site_id=site.id)
    from core.models import ClientAccess, Invite
    return render(request, "crm/setup.html", {
        "portal_users": ClientAccess.objects.filter(client=client).select_related("user"),
        "portal_invites": Invite.objects.filter(client=client, accepted_at__isnull=True),
        "site": site, "client": client, "ps": ps, "numbers": client.tracking_numbers.filter(active=True),
        "sources": TrackingNumber.SOURCES, "configured": twilio.configured(), "found": found, "pretty": twilio.pretty,
        "sid": (conf.get("TWILIO_ACCOUNT_SID") or "")[:6],
    })


def _push_numbers(client):
    """Tell each site's plugin which tracking number to show visitors from each source."""
    from data.models import Collector
    from data import push
    for col in Collector.objects.filter(site__client=client, enabled=True).select_related("site"):
        push.push(col)
