import csv
import io
import json

from django.conf import settings as dj_settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core import conf, security
from core.crypto import encrypt
from core.models import AppSettings, Site
from core.views_settings import staff_required
from data.ingest import find_or_create_person, norm_email

from . import events, render as rnd, sending, ses
from .models import Automation, AutomationStep, Campaign, Design, Send, SendingDomain, Settings, Subscription


def base_url(request=None):
    return request.build_absolute_uri("/").rstrip("/") if request else f"https://{dj_settings.DOMAIN}"


def _client(site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    if not site.client_id:
        raise Http404
    return site.client_main, site.client


# ------------------------------------------------------------------ the block editor (campaigns and automation steps)

def blocks_from_post(post):
    types = post.getlist("b_type")
    cols = {f: post.getlist(f"b_{f}") for f in ("text", "label", "url", "src", "alt", "left", "right")}
    out = []
    for i, t in enumerate(types):
        if t not in dict(rnd.BLOCK_TYPES):
            continue
        b = {"type": t}
        for f in rnd.FIELDS[t]:
            vals = cols.get(f, [])
            b[f] = (vals[i] if i < len(vals) else "")[:5000]
        out.append(b)
    return out


def edit_design(design, post):
    """Apply the editor's form to a design: fields, then one action (add, move, delete). Returns a message or ""."""
    design.subject = post.get("subject", design.subject)[:200]
    design.preheader = post.get("preheader", design.preheader)[:200]
    blocks = blocks_from_post(post) if "b_type" in post else list(design.blocks or [])
    act = post.get("act", "")
    kind, _, arg = act.partition(":")
    if kind == "add" and arg in dict(rnd.BLOCK_TYPES):
        blocks.append({"type": arg, **{f: "" for f in rnd.FIELDS[arg]}})
    elif kind in ("up", "down", "del") and arg.isdigit() and int(arg) < len(blocks):
        i = int(arg)
        if kind == "del":
            blocks.pop(i)
        elif kind == "up" and i > 0:
            blocks[i - 1], blocks[i] = blocks[i], blocks[i - 1]
        elif kind == "down" and i < len(blocks) - 1:
            blocks[i + 1], blocks[i] = blocks[i], blocks[i + 1]
    design.blocks = blocks[:40]
    design.save()


def preview_html(design, client):
    st, _ = Settings.objects.get_or_create(client=client)
    ctx = {"first_name": "Mary", "name": "Mary Smith", "business": client.name}
    return rnd.render(design, ctx, client.name, st.postal_address or "[postal address]", "#unsubscribe")[1]


# ------------------------------------------------------------------ pages

@login_required
def home(request, site_id):
    site, client = _client(site_id)
    st, _ = Settings.objects.get_or_create(client=client)
    subs = Subscription.objects.filter(client=client)
    counts = {r["status"]: r["n"] for r in subs.values("status").annotate(n=Count("id"))}
    camps = list(Campaign.objects.filter(client=client).select_related("design")[:20])
    for c in camps:
        agg = c.sends.aggregate(n=Count("id", filter=~Q(sent_at=None)), o=Count("id", filter=~Q(opened_at=None)), k=Count("id", filter=~Q(clicked_at=None)))
        c.n, c.open_pct, c.click_pct = agg["n"], round(100 * agg["o"] / agg["n"]) if agg["n"] else None, round(100 * agg["k"] / agg["n"]) if agg["n"] else None
    ok, why = sending.health(client)
    return render(request, "mailrocket/home.html", {
        "site": site, "client": client, "st": st, "counts": counts, "camps": camps, "ok": ok, "why": why,
        "autos": Automation.objects.filter(client=client).annotate(n=Count("enrollments")),
        "domains": SendingDomain.objects.filter(client=client), "configured": ses.configured(),
    })


@login_required
@staff_required
def setup(request, site_id):
    site, client = _client(site_id)
    st, _ = Settings.objects.get_or_create(client=client)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "aws" and request.user.is_superuser:
            app = AppSettings.load()
            if request.POST.get("key"):
                app.aws_key_id = request.POST["key"].strip()[:40]
            if request.POST.get("secret"):
                app.aws_secret_enc = encrypt(request.POST["secret"].strip())
            app.aws_region = request.POST.get("region", "").strip()[:20] or app.aws_region
            app.save(update_fields=["aws_key_id", "aws_secret_enc", "aws_region"])
            conf.clear()
            security.action(request, "Email: Amazon SES keys saved")
            messages.success(request, "Amazon SES connected.")
        elif do == "address":
            st.postal_address = request.POST.get("postal_address", "").strip()[:300]
            st.save(update_fields=["postal_address"])
            messages.success(request, "Saved.")
        elif do == "unpause":
            st.paused, st.paused_reason = False, ""
            st.save(update_fields=["paused", "paused_reason"])
            security.action(request, f"Email: unpaused {client.name}")
            messages.success(request, "Sending is back on. Watch the next campaign's bounces.")
        elif do == "domain":
            dom = request.POST.get("domain", "").strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
            if not dom or "." not in dom or not all(c.isalnum() or c in ".-" for c in dom):
                messages.error(request, "Enter a domain like mail.example.com.")
            elif SendingDomain.objects.filter(domain=dom).exists():
                messages.error(request, "That domain is already set up.")
            else:
                try:
                    tokens = ses.create_identity(dom)
                    SendingDomain.objects.create(client=client, domain=dom, dkim_tokens=tokens, from_name=client.name)
                    messages.success(request, f"Added {dom}. Put the DNS records below in place, then press Check.")
                except Exception as exc:
                    messages.error(request, f"Amazon SES said: {exc}")
        elif do in ("check", "sender", "remove"):
            d = get_object_or_404(SendingDomain, id=request.POST.get("id"), client=client)
            if do == "check":
                try:
                    ok, status = ses.verified(d.domain)
                    d.status, d.checked_at, d.error = (d.VERIFIED if ok else d.PENDING), timezone.now(), "" if ok else f"DNS not found yet ({status})"
                    d.save(update_fields=["status", "checked_at", "error"])
                    (messages.success if ok else messages.info)(request, f"{d.domain} is verified." if ok else "Not verified yet. DNS can take an hour.")
                except Exception as exc:
                    messages.error(request, str(exc))
            elif do == "sender":
                d.from_name = request.POST.get("from_name", "")[:120]
                d.from_local = (request.POST.get("from_local", "") or "hello").split("@")[0][:64]
                d.reply_to = request.POST.get("reply_to", "")[:254]
                d.save(update_fields=["from_name", "from_local", "reply_to"])
            else:
                d.delete()
        return redirect("email:setup", site_id=site.id)
    return render(request, "mailrocket/setup.html", {"site": site, "client": client, "st": st, "configured": ses.configured(),
                                                     "domains": SendingDomain.objects.filter(client=client)})


@login_required
def subscribers(request, site_id):
    site, client = _client(site_id)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "add" or do == "import":
            if request.POST.get("consent") != "1":
                messages.error(request, "Only add people who agreed to get emails from the business. Tick the box to confirm.")
                return redirect("email:subscribers", site_id=site.id)
            rows = []
            if do == "add":
                rows = [(request.POST.get("email", ""), request.POST.get("name", ""))]
            else:
                f = request.FILES.get("file")
                text = f.read().decode("utf-8-sig", errors="replace") if f and f.size < 5_000_000 else ""
                for r in csv.DictReader(io.StringIO(text)):
                    low = {k.lower().strip(): (v or "") for k, v in r.items() if k}
                    rows.append((low.get("email") or low.get("email address") or "", low.get("name") or
                                 f"{low.get('first name', '')} {low.get('last name', '')}".strip()))
            added = skipped = 0
            for email, name in rows[:20000]:
                if not norm_email(email):
                    skipped += 1
                    continue
                p = find_or_create_person(client, email=email, name=name, how="import")
                _, made = sending.subscribe(p, "import" if do == "import" else f"added by {request.user.get_username()}")
                added += int(made)
            security.action(request, f"Email: added {added} subscribers to {client.name}")
            messages.success(request, f"Added {added}." + (f" Skipped {skipped} without a valid email." if skipped else ""))
        elif do == "unsubscribe":
            Subscription.objects.filter(id=request.POST.get("id"), client=client).update(status=Subscription.UNSUBSCRIBED)
        return redirect("email:subscribers", site_id=site.id)
    q = (request.GET.get("status") or "subscribed")
    subs = Subscription.objects.filter(client=client, status=q).select_related("person").order_by("-consented_at")[:300]
    return render(request, "mailrocket/subscribers.html", {"site": site, "client": client, "subs": subs, "status": q,
                                                           "statuses": Subscription.STATUSES})


@login_required
@require_POST
def campaign_new(request, site_id):
    site, client = _client(site_id)
    design = Design.objects.create(subject="", blocks=rnd.STARTER)
    c = Campaign.objects.create(client=client, name=request.POST.get("name", "").strip()[:200] or "New email", design=design,
                                domain=SendingDomain.objects.filter(client=client, status=SendingDomain.VERIFIED).first())
    return redirect("email:campaign", campaign_id=c.id)


@login_required
def campaign(request, campaign_id):
    from .tasks import send_campaign_task
    c = get_object_or_404(Campaign.objects.select_related("client", "design", "domain"), id=campaign_id)
    client, site = c.client, c.client.main
    if request.method == "POST":
        do = request.POST.get("do", "save")
        if c.status in (Campaign.DRAFT, Campaign.SCHEDULED):
            edit_design(c.design, request.POST)
            c.name = request.POST.get("name", c.name)[:200]
            if request.POST.get("audience") in dict(Campaign.AUDIENCES):
                c.audience = request.POST["audience"]
            c.tag = request.POST.get("tag", c.tag)[:60]
            did = request.POST.get("domain")
            if did:
                c.domain = SendingDomain.objects.filter(id=did, client=client).first()
            c.save()
        if do == "test":
            if not request.user.email:
                messages.error(request, "Add your email on your Account page first.")
            elif not c.domain or c.domain.status != SendingDomain.VERIFIED:
                messages.error(request, "Pick a verified sending domain first.")
            else:
                st, _ = Settings.objects.get_or_create(client=client)
                subject, html, text = rnd.render(c.design, {"first_name": request.user.first_name}, client.name, st.postal_address, base_url(request))
                try:
                    ses.send(f"{c.domain.from_name or client.name} <{c.domain.from_address}>", request.user.email, "[Test] " + subject, html, text, base_url(request))
                    messages.success(request, f"Test sent to {request.user.email}.")
                except Exception as exc:
                    messages.error(request, f"Couldn't send the test: {exc}")
        elif do in ("send", "schedule"):
            ok, why = sending.health(client)
            if not request.user.is_staff:
                messages.error(request, "Only people who can change settings can send to a list.")
            elif not ok:
                messages.error(request, why)
            elif not c.design.subject.strip():
                messages.error(request, "Add a subject line.")
            elif not c.domain or c.domain.status != SendingDomain.VERIFIED:
                messages.error(request, "Pick a verified sending domain first.")
            elif do == "schedule":
                from datetime import datetime
                try:
                    c.send_at = timezone.make_aware(datetime.fromisoformat(request.POST.get("send_at", "")))
                    c.status, c.approved_by = Campaign.SCHEDULED, request.user
                    c.save(update_fields=["send_at", "status", "approved_by"])
                    messages.success(request, f"Scheduled for {timezone.localtime(c.send_at):%b %-d at %-I:%M %p}.")
                except ValueError:
                    messages.error(request, "Pick a date and time.")
            else:
                c.approved_by, c.status = request.user, Campaign.SENDING
                c.save(update_fields=["approved_by", "status"])
                send_campaign_task.delay(c.id, base_url(request))
                security.action(request, f"Email: sent campaign {c.name} for {client.name}")
                messages.success(request, "Sending now. Numbers fill in as people open it.")
        elif do == "stop" and c.status in (Campaign.SENDING, Campaign.SCHEDULED):
            c.status = Campaign.STOPPED
            c.save(update_fields=["status"])
            messages.success(request, "Stopped. Anyone already sent to keeps theirs; nobody else gets it.")
        return redirect("email:campaign", campaign_id=c.id)
    stats = c.sends.aggregate(n=Count("id", filter=~Q(sent_at=None)), d=Count("id", filter=Q(delivered=True)), o=Count("id", filter=~Q(opened_at=None)),
                              k=Count("id", filter=~Q(clicked_at=None)), b=Count("id", filter=Q(bounced=True)), x=Count("id", filter=Q(complained=True)))
    return render(request, "mailrocket/campaign.html", {
        "site": site, "client": client, "c": c, "design": c.design, "editable": c.status in (Campaign.DRAFT, Campaign.SCHEDULED),
        "audiences": Campaign.AUDIENCES, "domains": SendingDomain.objects.filter(client=client, status=SendingDomain.VERIFIED),
        "audience_n": len(sending.audience(c)), "stats": stats, "block_types": rnd.BLOCK_TYPES, "preview": preview_html(c.design, client),
    })


@login_required
def automations(request, site_id):
    site, client = _client(site_id)
    if request.method == "POST":
        if request.POST.get("do") == "new":
            a = Automation.objects.create(client=client, name=request.POST.get("name", "").strip()[:200] or "Welcome series",
                                          trigger=request.POST.get("trigger") if request.POST.get("trigger") in dict(Automation.TRIGGERS) else "signup",
                                          domain=SendingDomain.objects.filter(client=client, status=SendingDomain.VERIFIED).first())
            AutomationStep.objects.create(automation=a, order=0, wait_days=0, design=Design.objects.create(subject="Welcome!", blocks=rnd.STARTER))
            return redirect("email:automation", automation_id=a.id)
    return render(request, "mailrocket/automations.html", {"site": site, "client": client, "triggers": Automation.TRIGGERS,
                                                           "autos": Automation.objects.filter(client=client).annotate(n=Count("enrollments"))})


@login_required
def automation(request, automation_id):
    a = get_object_or_404(Automation.objects.select_related("client"), id=automation_id)
    client, site = a.client, a.client.main
    step_id = request.GET.get("step") or request.POST.get("step")
    steps = list(a.steps.select_related("design"))
    step = next((s for s in steps if str(s.id) == str(step_id)), steps[0] if steps else None)
    if request.method == "POST":
        do = request.POST.get("do", "save")
        a.name = request.POST.get("name", a.name)[:200]
        if request.POST.get("trigger") in dict(Automation.TRIGGERS):
            a.trigger = request.POST["trigger"]
        a.trigger_value = request.POST.get("trigger_value", a.trigger_value)[:80]
        did = request.POST.get("domain")
        if did:
            a.domain = SendingDomain.objects.filter(id=did, client=client).first()
        if do == "on":
            if not a.domain or a.domain.status != SendingDomain.VERIFIED:
                messages.error(request, "Pick a verified sending domain first.")
            elif not request.user.is_staff:
                messages.error(request, "Only people who can change settings can switch automations on.")
            else:
                a.active = True
                messages.success(request, "On. New people who match start the series.")
        elif do == "off":
            a.active = False
        a.save()
        if step:
            edit_design(step.design, request.POST)
            try:
                step.wait_days = max(0, min(365, int(request.POST.get("wait_days", step.wait_days))))
            except ValueError:
                pass
            step.save(update_fields=["wait_days"])
        if do == "add_step":
            step = AutomationStep.objects.create(automation=a, order=len(steps), wait_days=3,
                                                 design=Design.objects.create(subject="", blocks=rnd.STARTER))
        elif do == "del_step" and step and len(steps) > 1:
            step.design.delete()
            step = None
        return redirect(reverse("email:automation", args=[a.id]) + (f"?step={step.id}" if step else ""))
    return render(request, "mailrocket/automation.html", {
        "site": site, "client": client, "a": a, "steps": steps, "step": step, "design": step.design if step else None,
        "triggers": Automation.TRIGGERS, "domains": SendingDomain.objects.filter(client=client, status=SendingDomain.VERIFIED),
        "block_types": rnd.BLOCK_TYPES, "preview": preview_html(step.design, client) if step else "",
        "sent": Send.objects.filter(step__automation=a).exclude(sent_at=None).count(),
    })


# ------------------------------------------------------------------ public: unsubscribe, SES events

@csrf_exempt
def unsubscribe(request, token):
    sid = sending.read_token(token)
    sub = Subscription.objects.select_related("client").filter(id=sid).first() if sid else None
    if not sub:
        return render(request, "mailrocket/unsubscribe.html", {"state": "bad"}, status=404)
    if request.method == "POST":  # the button, or a mail app's one-click unsubscribe
        if sub.status == Subscription.SUBSCRIBED:
            sub.status = Subscription.UNSUBSCRIBED
            sub.save(update_fields=["status", "changed_at"])
        return render(request, "mailrocket/unsubscribe.html", {"state": "done", "sub": sub})
    return render(request, "mailrocket/unsubscribe.html", {"state": "ask", "sub": sub})


@csrf_exempt
@require_POST
def ses_events(request):
    try:
        msg = json.loads(request.body)
    except ValueError:
        return HttpResponse("bad json", status=400)
    if not events.verify(msg):
        return HttpResponse("bad signature", status=403)
    if msg.get("Type") == "SubscriptionConfirmation":
        events.confirm(msg)
        return HttpResponse("confirmed")
    try:
        inner = json.loads(msg.get("Message", "{}"))
    except ValueError:
        return HttpResponse("ignored")
    return HttpResponse(events.apply(inner))
