"""Lead Rocket pages for the website tools and follow-ups: Forms, Inbox (chat), Bookings, Automations, Website setup."""
import csv
import json
from datetime import date, datetime, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.models import Client

from core import conf

from . import automation, booking, chat, forms_, leads, messaging, notify, public
from . import hours as hours_
from .models import Activity, Appointment, ChatThread, Form, FormEntry, Lead, Service, TimeOff, Workflow, WorkflowRun
from .views import _client


def _crm_clients():
    return [c for c in Client.objects.order_by("name") if "crm" in (c.areas or [])]


def _int(raw, default=0, lo=0, hi=10**6):
    try:
        return max(lo, min(hi, int(raw)))
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------ website setup (the one script, chat settings)

def push_widget(client):
    """Tell the client's WordPress plugin to load our script (plugin 1.7.0+). Returns '' or what went wrong."""
    from core import connector
    site = client.main
    w = public.widget_of(client)
    if not site or not connector._plugin_at_least(site, "1.7.0"):
        return "Paste the snippet into the site, or update the Query Rocket Connector plugin to 1.7.0 to do it for you."
    try:
        connector.call(site, "POST", "/widget", {"hub": notify.base_url(), "key": w.key, "on": True}, timeout=20)
    except connector.ConnectorError as exc:
        return str(exc)[:200]
    return ""


@login_required
def website(request, site_id):
    site, client = _client(site_id)
    w = public.widget_of(client)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "chat":
            w.chat_on = request.POST.get("chat_on") == "1"
            w.chat_title = request.POST.get("chat_title", "").strip()[:80] or w.chat_title
            w.chat_greeting = request.POST.get("chat_greeting", "").strip()[:300] or w.chat_greeting
            w.chat_away = request.POST.get("chat_away", "").strip()[:300] or w.chat_away
            w.chat_ask_after = _int(request.POST.get("chat_ask_after"), 2, 1, 60)
            w.chat_position = "left" if request.POST.get("chat_position") == "left" else "right"
            w.chat_hours = hours_.from_post(request.POST) if request.POST.get("chat_hours_on") == "1" else {}
            color = request.POST.get("color", "")
            if len(color) == 7 and color.startswith("#"):
                w.color = color
            w.save()
            messages.success(request, "Chat settings saved.")
        elif do == "install":
            err = push_widget(client)
            (messages.error if err else messages.success)(request, err or "Sent to the website. Forms, chat and booking load from there now.")
        return redirect("crm:website", site_id=site.id)
    base = notify.base_url() if notify.base_url().startswith("https") else request.build_absolute_uri("/").rstrip("/")
    return render(request, "crm/website.html", {
        "site": site, "client": client, "w": w, "snippet": f'<script src="{base}/w/{w.key}/loader.js" async></script>',
        "forms": Form.objects.filter(client=client, active=True), "hours": hours_.rows(w.chat_hours or hours_.WEEKDAYS_8_5),
        "chat_hours_on": bool(w.chat_hours), "book": booking.settings_for(client), "base": base})


# ------------------------------------------------------------------ forms

@login_required
def forms_list(request, site_id):
    site, client = _client(site_id)
    if request.method == "POST" and request.POST.get("do") == "new":
        f = forms_.new_form(client, request.POST.get("starter", "contact"))
        return redirect("crm:form", form_id=f.id)
    week = timezone.now() - timedelta(days=30)
    rows = Form.objects.filter(client=client).annotate(
        n=Count("entries", filter=Q(entries__spam=False)), recent=Count("entries", filter=Q(entries__spam=False, entries__at__gte=week)))
    return render(request, "crm/forms.html", {"site": site, "client": client, "rows": rows, "starters": forms_.STARTERS})


@login_required
def form_edit(request, form_id):
    form = get_object_or_404(Form.objects.select_related("client"), id=form_id)
    client = form.client
    site = client.main
    if request.method == "POST":
        do = request.POST.get("do", "save")
        if do == "delete":
            if form.entries.exists():
                form.active = False
                form.save(update_fields=["active"])
                messages.success(request, "Form switched off (its entries are kept).")
            else:
                form.delete()
                messages.success(request, "Form deleted.")
            return redirect("crm:forms", site_id=site.id)
        try:
            raw = json.loads(request.POST.get("fields_json") or "[]")
        except ValueError:
            raw = form.fields
        form.fields = forms_.clean_fields(raw)
        form.name = request.POST.get("name", "").strip()[:120] or form.name
        form.submit_label = request.POST.get("submit_label", "").strip()[:60] or "Send"
        form.success_message = request.POST.get("success_message", "").strip()[:500] or form.success_message
        url = request.POST.get("redirect_url", "").strip()
        form.redirect_url = url if url.startswith(("https://", "http://")) else ""
        form.optin_label = request.POST.get("optin_label", "").strip()[:200]
        form.optin_tag = request.POST.get("optin_tag", "").strip()[:60]
        form.active = request.POST.get("active") == "1"
        form.save()
        if request.headers.get("X-Requested-With") == "fetch":
            return JsonResponse({"ok": True, "fields": form.fields})
        messages.success(request, "Form saved.")
        return redirect("crm:form", form_id=form.id)
    w = public.widget_of(client)
    return render(request, "crm/form_edit.html", {
        "site": site, "client": client, "form": form, "w": w, "types": Form.FIELD_TYPES, "types_map": dict(Form.FIELD_TYPES), "fields_json": json.dumps(form.fields),
        "embed": f'<div data-qr-form="{form.key}"></div>', "shortcode": f'[query_rocket_form id="{form.key}"]',
        "link": f"{request.build_absolute_uri('/').rstrip('/')}/w/{w.key}/f/{form.key}/"})


@login_required
def form_entries(request, form_id):
    form = get_object_or_404(Form.objects.select_related("client"), id=form_id)
    show_spam = request.GET.get("spam") == "1"
    qs = form.entries.filter(spam=show_spam).select_related("lead", "person")
    if request.method == "POST":
        entry = get_object_or_404(FormEntry, id=request.POST.get("entry"), form=form)
        if request.POST.get("do") == "not_spam" and entry.spam:
            entry.spam = False
            entry.save(update_fields=["spam"])
            data = {"fields": {}, "ms": 99999, "page": entry.page}
            for f in form.fields:
                val = next((v for k, v in entry.data if k == f["label"]), "")
                data["fields"][f["id"]] = val.split(", ") if f["type"] == "checkbox" else val
            entry.delete()
            forms_.submit(form, data, request)
            messages.success(request, "Moved out of spam and turned into a lead.")
        elif request.POST.get("do") == "spam" and not entry.spam:
            entry.spam = True
            entry.save(update_fields=["spam"])
        return redirect(reverse("crm:form_entries", args=[form.id]) + ("?spam=1" if show_spam else ""))
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{form.name[:40]}-entries.csv"'
        labels = [f["label"] for f in form.fields if f["type"] != "heading"]
        wr = csv.writer(resp)
        wr.writerow(["Sent", *labels, "Page"])
        for e in qs.iterator():
            d = dict(e.data)
            wr.writerow([timezone.localtime(e.at).strftime("%Y-%m-%d %H:%M"), *[d.get(l, "") for l in labels], e.page])
        return resp
    return render(request, "crm/form_entries.html", {"site": form.client.main, "client": form.client, "form": form,
                                                     "rows": qs[:300], "spam": show_spam,
                                                     "spam_count": form.entries.filter(spam=True).count()})


# ------------------------------------------------------------------ inbox (website chat)

def _threads(clients, request):
    qs = ChatThread.objects.filter(client__in=clients).select_related("client", "person", "lead")
    if request.GET.get("show") != "all":
        qs = qs.filter(closed=False)
    return qs[:200]


@login_required
def inbox(request, site_id=None):
    site = client = None
    if site_id:
        site, client = _client(site_id)
        clients = [client]
    else:
        clients = _crm_clients()
    threads = list(_threads(clients, request))
    current = None
    want = request.GET.get("chat")
    if want:
        current = next((t for t in threads if str(t.id) == want), None) or ChatThread.objects.filter(
            id=_int(want), client__in=clients).select_related("client", "person", "lead").first()
    elif threads:
        current = threads[0]
    if current:
        ChatThread.objects.filter(id=current.id).update(staff_read_at=timezone.now())
    return render(request, "crm/inbox.html", {"site": site, "client": client, "threads": threads, "t": current, "all": not site_id,
                                              "show_all": request.GET.get("show") == "all",
                                              **(_thread_ctx(current) if current else {})})


def _thread_ctx(t):
    ok_text, _ = messaging.text_ready(t.client)
    ok_email, _ = messaging.email_ready(t.client)
    return {"can_text": bool(t.person and t.person.phone and ok_text and not t.person.texts_off),
            "can_email": bool(t.person and t.person.email and (ok_email or conf.email_configured()))}


def thread_messages(t, after=0):
    return [{"id": m.id, "who": m.who, "by": (m.by.first_name or m.by.username) if m.by else "", "body": m.body,
             "at": timezone.localtime(m.at).strftime("%-I:%M %p").lower()} for m in t.messages.filter(id__gt=after).select_related("by")]


def chat_json(request, t, user):
    """Shared by the team inbox and the business's inbox: read new messages, send one, close."""
    if request.method == "POST":
        do = request.POST.get("do", "send")
        body = request.POST.get("body", "")
        if do == "send":
            chat.staff_says(t, body, user)
        elif do in ("text", "email") and t.person:
            lead = t.lead or leads.open_lead(t.person)
            try:
                if do == "text":
                    notify.text(t.person, body)
                else:
                    notify.email(t.person, f"Re: your question for {t.client.name}", body, signer=(user.get_full_name() or user.username) + "\n" + t.client.name)
                chat.say(t, "staff", body, by=user)
                leads.log(t.person, Activity.TEXT if do == "text" else Activity.EMAIL, f"We {'texted' if do == 'text' else 'emailed'} (from chat): {body}", lead=lead, by=user)
            except notify.NotSent as exc:
                return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        elif do == "close":
            t.closed = not t.closed
            t.save(update_fields=["closed"])
        ChatThread.objects.filter(id=t.id).update(staff_read_at=timezone.now())
    t.refresh_from_db()
    return JsonResponse({"ok": True, "messages": thread_messages(t, _int(request.GET.get("after"))), "here": t.visitor_here,
                         "closed": t.closed})


@login_required
def chat_thread(request, thread_id):
    t = get_object_or_404(ChatThread.objects.select_related("client", "person", "lead"), id=thread_id)
    return chat_json(request, t, request.user)


@login_required
def inbox_counts(request):
    """For the nav badge: open chats with an unanswered visitor message."""
    n = sum(1 for t in ChatThread.objects.filter(closed=False, last_at__gte=timezone.now() - timedelta(days=7)) if t.unread)
    return JsonResponse({"unread": n})


# ------------------------------------------------------------------ bookings

def _when(raw, tzname):
    try:
        t = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=hours_.zone(tzname))


@login_required
def bookings(request, site_id=None):
    if not site_id:
        clients = _crm_clients()
        now = timezone.now()
        upcoming = Appointment.objects.filter(client__in=clients, status=Appointment.BOOKED, starts_at__gte=now - timedelta(hours=2)).select_related(
            "client", "service", "person")[:200]
        return render(request, "crm/bookings_all.html", {"rows": upcoming, "all": True})
    site, client = _client(site_id)
    s = booking.settings_for(client)
    tz = hours_.zone(s.tz)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "settings":
            s.on = request.POST.get("on") == "1"
            s.title = request.POST.get("title", "").strip()[:120] or "Book a time"
            s.intro = request.POST.get("intro", "").strip()[:500]
            s.tz = request.POST.get("tz") if request.POST.get("tz") in hours_.TIMEZONES else s.tz
            s.hours = hours_.from_post(request.POST)
            s.min_notice_hours = _int(request.POST.get("min_notice_hours"), 4, 0, 24 * 14)
            s.days_ahead = _int(request.POST.get("days_ahead"), 30, 1, 365)
            s.buffer_minutes = _int(request.POST.get("buffer_minutes"), 15, 0, 240)
            s.step_minutes = _int(request.POST.get("step_minutes"), 30, 5, 240)
            s.per_slot = _int(request.POST.get("per_slot"), 1, 1, 20)
            s.remind_hours = _int(request.POST.get("remind_hours"), 24, 0, 168)
            s.ask_address = request.POST.get("ask_address") == "1"
            s.confirm_text = request.POST.get("confirm_text") == "1"
            s.save()
            messages.success(request, "Booking settings saved.")
        elif do == "service":
            sv = Service.objects.filter(id=_int(request.POST.get("id")), client=client).first() or Service(client=client, order=client.services.count())
            sv.name = request.POST.get("name", "").strip()[:120] or "Appointment"
            sv.minutes = _int(request.POST.get("minutes"), 60, 5, 60 * 12)
            sv.description = request.POST.get("description", "").strip()[:300]
            sv.price_note = request.POST.get("price_note", "").strip()[:60]
            sv.active = request.POST.get("active", "1") == "1"
            sv.save()
            messages.success(request, f"Saved {sv.name}.")
        elif do == "service_del":
            sv = Service.objects.filter(id=_int(request.POST.get("id")), client=client).first()
            if sv:
                if sv.appointments.exists():
                    sv.active = False
                    sv.save(update_fields=["active"])
                else:
                    sv.delete()
        elif do == "off":
            a, b = _when(request.POST.get("starts"), s.tz), _when(request.POST.get("ends"), s.tz)
            if a and b and b > a:
                TimeOff.objects.create(client=client, starts_at=a, ends_at=b, note=request.POST.get("note", "")[:120])
                messages.success(request, "Time blocked off.")
            else:
                messages.error(request, "Pick a start and an end.")
        elif do == "off_del":
            TimeOff.objects.filter(id=_int(request.POST.get("id")), client=client).delete()
        elif do == "add":
            sv = Service.objects.filter(id=_int(request.POST.get("service")), client=client).first()
            start = _when(request.POST.get("start"), s.tz)
            try:
                if not start:
                    raise booking.CantBook("Pick a date and time.")
                booking.book(client, sv, start, name=request.POST.get("name", "")[:120], email=request.POST.get("email", "")[:254],
                             phone=request.POST.get("phone", "")[:40], notes=request.POST.get("notes", "")[:2000],
                             address=request.POST.get("address", "")[:300], by=request.user)
                messages.success(request, "Booked. The confirmation goes out to them now.")
            except booking.CantBook as exc:
                messages.error(request, str(exc))
        elif do == "feed_reset":
            booking.new_feed_token(s)
            messages.success(request, "New calendar link made. The old one stops working.")
        return redirect(reverse("crm:bookings", args=[site.id]) + request.POST.get("anchor", ""))
    try:
        day = date.fromisoformat(request.GET.get("week", ""))
    except ValueError:
        day = timezone.now().astimezone(tz).date()
    week = booking.week_of(client, day)
    w = public.widget_of(client)
    base = request.build_absolute_uri("/").rstrip("/")
    return render(request, "crm/bookings.html", {
        "site": site, "client": client, "s": s, "week": week, "day": day, "prev": day - timedelta(days=7), "next": day + timedelta(days=7),
        "services": Service.objects.filter(client=client), "off": TimeOff.objects.filter(client=client, ends_at__gte=timezone.now()),
        "hours": hours_.rows(s.hours), "timezones": hours_.TIMEZONES, "tz": tz,
        "link": f"{base}/w/{w.key}/book/", "feed": f"{base}/w/feed/{s.feed_token}.ics", "embed": '<div data-qr-booking></div>',
        "upcoming": Appointment.objects.filter(client=client, status=Appointment.BOOKED, starts_at__gte=timezone.now()).select_related("person", "service")[:50]})


@login_required
@require_POST
def appointment(request, appt_id):
    a = get_object_or_404(Appointment.objects.select_related("client", "person", "service"), id=appt_id)
    do = request.POST.get("do")
    if do in ("done", "no_show"):
        a.status = Appointment.DONE if do == "done" else Appointment.NO_SHOW
        a.save(update_fields=["status"])
        leads.log(a.person, Activity.BOOKED, f"Marked {a.get_status_display().lower()}: {booking.local_label(a)}", lead=a.lead, by=request.user)
    elif do == "cancel":
        booking.cancel(a, by=request.user, why=request.POST.get("why", "")[:300], notify_them=request.POST.get("tell") == "1")
    elif do == "move":
        start = _when(request.POST.get("start"), booking.tz_of(a.client))
        try:
            if not start:
                raise booking.CantBook("Pick a new time.")
            booking.reschedule(a, start, by=request.user)
            messages.success(request, "Moved. They get a new confirmation.")
        except booking.CantBook as exc:
            messages.error(request, str(exc))
    nxt = request.POST.get("next", "")
    return redirect(nxt if nxt.startswith("/") else reverse("crm:bookings", args=[a.client.main.id]))


# ------------------------------------------------------------------ automations

@login_required
def automations(request, site_id):
    site, client = _client(site_id)
    if request.method == "POST":
        key = request.POST.get("template")
        if key in automation.TEMPLATES:
            wf = automation.from_template(client, key)
        else:
            wf = Workflow.objects.create(client=client, name="New automation", trigger="new_lead")
        return redirect("crm:automation", workflow_id=wf.id)
    rows = Workflow.objects.filter(client=client).annotate(
        active=Count("runs", filter=Q(runs__status=WorkflowRun.ACTIVE)), total=Count("runs"))
    return render(request, "crm/automations.html", {"site": site, "client": client, "rows": rows, "templates": automation.TEMPLATES,
                                                    "describe": automation.describe})


@login_required
def automation_edit(request, workflow_id):
    wf = get_object_or_404(Workflow.objects.select_related("client"), id=workflow_id)
    client = wf.client
    site = client.main
    if request.method == "POST":
        do = request.POST.get("do", "save")
        if do == "delete":
            wf.delete()
            messages.success(request, "Automation deleted.")
            return redirect("crm:automations", site_id=site.id)
        if do == "stop_run":
            run = WorkflowRun.objects.filter(id=_int(request.POST.get("run")), workflow=wf, status=WorkflowRun.ACTIVE).first()
            if run:
                run.status, run.stopped_reason = WorkflowRun.STOPPED, f"Stopped by {request.user.get_username()}"
                run.history = (run.history or []) + [[timezone.now().isoformat(), run.stopped_reason]]
                run.save(update_fields=["status", "stopped_reason", "history"])
            return redirect("crm:automation", workflow_id=wf.id)
        wf.name = request.POST.get("name", "").strip()[:120] or wf.name
        if request.POST.get("trigger") in dict(Workflow.TRIGGERS):
            wf.trigger = request.POST["trigger"]
        wf.trigger_value = request.POST.get("trigger_value", "").strip()[:60]
        try:
            wf.steps = automation.clean_steps(json.loads(request.POST.get("steps_json") or "[]"))
        except ValueError:
            pass
        wf.stop_on_reply = request.POST.get("stop_on_reply") == "1"
        wf.quiet_hours = request.POST.get("quiet_hours") == "1"
        wf.once_per_person_days = _int(request.POST.get("once_per_person_days"), 0, 0, 365)
        if do == "on":
            if not request.user.is_staff:
                messages.error(request, "Only people who can change settings can turn automations on.")
            elif not wf.steps:
                messages.error(request, "Add at least one step first.")
            else:
                wf.on, wf.turned_on_by, wf.turned_on_at = True, (request.user.get_full_name() or request.user.username)[:150], timezone.now()
                messages.success(request, "On. It starts for the next lead that matches (not for past ones).")
        elif do == "off":
            wf.on = False
            messages.success(request, "Off. Anyone part-way through pauses where they are.")
        else:
            messages.success(request, "Saved.")
        wf.save()
        return redirect("crm:automation", workflow_id=wf.id)
    ok_text, _ = messaging.text_ready(client)
    ok_email, _ = messaging.email_ready(client)
    return render(request, "crm/automation.html", {
        "site": site, "client": client, "wf": wf, "triggers": Workflow.TRIGGERS, "step_types": automation.STEP_TYPES,
        "steps_json": json.dumps(wf.steps), "stages": Lead.STAGES, "stages_list": [list(x) for x in Lead.STAGES],
        "step_names": dict(automation.STEP_TYPES),
        "forms": Form.objects.filter(client=client), "tags": automation.TAGS, "ok_text": ok_text,
        "ok_email": ok_email or conf.email_configured(), "inbound": bool(conf.get("INBOUND_EMAIL_DOMAIN")),
        "runs": wf.runs.select_related("person", "lead")[:50],
        "counts": {"active": wf.runs.filter(status=WorkflowRun.ACTIVE).count(), "done": wf.runs.filter(status=WorkflowRun.DONE).count(),
                   "stopped": wf.runs.filter(status=WorkflowRun.STOPPED).count()}})
