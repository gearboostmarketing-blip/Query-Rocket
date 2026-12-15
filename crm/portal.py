"""Lead Rocket for the client: the business owner (or their front desk) sees their own leads, calls and follow-ups,
and can work them. Locked to their own business by core.access; every lookup here is also filtered by their client."""
from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core import areas

from . import leads, twilio
from .models import Activity, Call, Lead, Task


def _me(request):
    acc = areas.client_access(request.user)
    if not acc:
        raise Http404  # staff use Lead Rocket itself
    return acc, acc.client


def _render(request, tpl, ctx):
    acc, client = _me(request)
    return render(request, tpl, {"acc": acc, "client": client, **ctx})


@login_required
def home(request):
    acc, client = _me(request)
    now = timezone.now()
    waiting = Lead.objects.filter(client=client, stage=Lead.NEW, first_response_at=None).select_related("person").order_by("created_at")
    tasks = Task.objects.filter(client=client, done_at=None, due_at__lte=now + timedelta(days=1)).select_related("lead", "person").order_by("due_at")[:20]
    week = now - timedelta(days=7)
    stats = {
        "new": Lead.objects.filter(client=client, created_at__gte=week).count(),
        "calls": Call.objects.filter(client=client, started_at__gte=week).count(),
        "missed": Call.objects.filter(client=client, started_at__gte=week, status__in=("missed", "busy", "failed")).count(),
        "won": Lead.objects.filter(client=client, stage=Lead.WON, closed_at__gte=week).count(),
    }
    recent = Lead.objects.filter(client=client).select_related("person").order_by("-created_at")[:12]
    from data.models import Report
    reports = Report.objects.filter(client=client, status=Report.SENT)[:6]
    return _render(request, "portal/home.html", {"waiting": waiting, "tasks": tasks, "stats": stats, "recent": recent, "now": now,
                                                 "reports": reports})


@login_required
def lead_list(request):
    acc, client = _me(request)
    qs = Lead.objects.filter(client=client).select_related("person")
    stage = request.GET.get("stage", "open")
    if stage == "open":
        qs = qs.filter(stage__in=Lead.OPEN)
    elif stage in dict(Lead.STAGES):
        qs = qs.filter(stage=stage)
    q = (request.GET.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(person__name__icontains=q) | Q(title__icontains=q) | Q(summary__icontains=q))
    return _render(request, "portal/leads.html", {"leads": qs.order_by("-created_at")[:300], "stage": stage, "q": q, "stages": Lead.STAGES})


@login_required
def lead(request, lead_id):
    acc, client = _me(request)
    ld = get_object_or_404(Lead.objects.select_related("person"), id=lead_id, client=client)
    p = ld.person
    if request.method == "POST":
        if not acc.can_edit:
            messages.error(request, "Your access is look-only. Ask your marketing team to change that.")
            return redirect("portal:lead", lead_id=ld.id)
        do = request.POST.get("do")
        if do == "log":
            kind = request.POST.get("kind")
            if kind not in (Activity.NOTE, Activity.CALL_OUT, Activity.TEXT, Activity.EMAIL):
                raise Http404
            leads.log(p, kind, request.POST.get("body", "").strip()[:4000], lead=ld, by=request.user)
            if ld.stage == Lead.NEW and kind != Activity.NOTE:
                leads.set_stage(ld, Lead.CONTACTED, by=request.user)
            messages.success(request, "Saved.")
        elif do == "stage":
            raw = (request.POST.get("value") or "").replace("$", "").replace(",", "").strip()
            try:
                value = int(round(float(raw) * 100)) if raw else None
            except ValueError:
                value = None
            if leads.set_stage(ld, request.POST.get("stage"), by=request.user, value_cents=value, lost_reason=request.POST.get("lost_reason", "")):
                messages.success(request, f"Moved to {ld.get_stage_display()}.")
            elif value is not None and value != ld.value_cents:
                ld.value_cents = value
                ld.save(update_fields=["value_cents"])
                messages.success(request, "Job value saved.")
        elif do == "ask_review":
            from localrocket import asking
            try:
                asking.ask(ld, "text" if request.POST.get("channel") == "text" else "email", request.user)
                messages.success(request, f"Asked {p} for a Google review.")
            except asking.CantAsk as exc:
                messages.error(request, str(exc))
            except Exception:
                messages.error(request, "It didn't send. Try again in a minute.")
        elif do in ("text", "email"):
            from . import messaging
            try:
                if do == "text":
                    messaging.send_text(ld, request.POST.get("body", ""), by=request.user)
                else:
                    messaging.send_email(ld, request.POST.get("subject", ""), request.POST.get("body", ""), by=request.user)
                messages.success(request, "Sent.")
            except messaging.CantSend as exc:
                messages.error(request, str(exc))
            except Exception:
                messages.error(request, "It didn't send. Try again in a minute.")
        elif do == "task":
            title = request.POST.get("title", "").strip()[:200]
            try:
                due = timezone.make_aware(datetime.fromisoformat(request.POST.get("due", ""))) if request.POST.get("due") else timezone.now() + timedelta(days=1)
            except ValueError:
                due = timezone.now() + timedelta(days=1)
            if title:
                Task.objects.create(client=client, person=p, lead=ld, title=title, due_at=due)
                messages.success(request, "Follow-up added.")
        elif do == "task_done":
            t = get_object_or_404(Task, id=request.POST.get("task"), client=client, lead=ld)
            t.done_at = None if t.done_at else timezone.now()
            t.save(update_fields=["done_at"])
            if t.done_at:
                leads.log(p, Activity.TASK, t.title, lead=ld, by=request.user)
        return redirect("portal:lead", lead_id=ld.id)
    timeline = [{"at": a.at, "kind": a.get_kind_display(), "body": a.body, "by": a.by} for a in p.crm_activity.filter(client=client).select_related("by")[:200]]
    return _render(request, "portal/lead.html", {
        "lead": ld, "p": p, "timeline": timeline, "tasks": ld.tasks.all(), "calls": ld.calls.filter(client=client)[:20],
        "stages": Lead.STAGES, "lost_reasons": Lead.LOST_REASONS, "next": leads.next_action(ld), **_compose(ld), **_review(ld)})


def _review(ld):
    if ld.stage != Lead.WON or "local" not in (ld.client.areas or []):
        return {}
    from localrocket import asking
    return {"show_ask": True, "can_ask": bool(asking.link_for(ld.client)), "asked": asking.asked(ld)}


def _compose(ld):
    from .views import _compose_ctx
    return _compose_ctx(ld)


@login_required
def calls(request):
    acc, client = _me(request)
    qs = Call.objects.filter(client=client).select_related("tracking", "person", "lead").order_by("-started_at")
    if request.GET.get("show") == "missed":
        qs = qs.filter(status__in=("missed", "busy", "failed"))
    return _render(request, "portal/calls.html", {"calls": qs[:200], "show": request.GET.get("show", "")})


@login_required
def recording(request, call_id):
    acc, client = _me(request)
    call = get_object_or_404(Call, id=call_id, client=client)
    if not call.recording_sid:
        raise Http404
    try:
        data = twilio.recording_audio(call.recording_sid)
    except twilio.TwilioError as exc:
        return HttpResponse(str(exc), status=502)
    resp = HttpResponse(data, content_type="audio/mpeg")
    resp["Cache-Control"] = "private, no-store"
    return resp
