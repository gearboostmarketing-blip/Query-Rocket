import csv
import io
import json

from django.conf import settings as dj_settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import models
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core import conf, security, wp_images
from core.crypto import encrypt
from core.models import AppSettings, Site
from core.views_settings import staff_required
from data.ingest import find_or_create_person, norm_email

from . import builder, doc as rdoc, events, render as rnd, sending, ses
from .models import Automation, AutomationStep, Campaign, Design, Send, SendingDomain, Settings, Subscription


def base_url(request=None):
    return request.build_absolute_uri("/").rstrip("/") if request else f"https://{dj_settings.DOMAIN}"


def _client(site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    if not site.client_id:
        raise Http404
    return site.client_main, site.client


# ------------------------------------------------------------------ the block editor (campaigns and automation steps)

def edit_design(design, post, user=None):
    """Apply the builder's fields from a page form (the builder also autosaves on its own)."""
    if "subject" in post:
        design.subject = post.get("subject", "")[:200]
    if "preheader" in post:
        design.preheader = post.get("preheader", "")[:200]
    if post.get("doc"):
        try:
            design.doc = rdoc.clean(json.loads(post["doc"]))
        except ValueError:
            pass
    if user:
        design.updated_by = user.get_username()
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
    from .reporting import summary
    for c in camps:
        agg = summary(c.sends.all())
        c.n = agg["sent"]
        c.open_pct, c.click_pct = (round(agg["real_open_pct"]), round(agg["click_pct"])) if agg["sent"] else (None, None)
    ok, why = sending.health(client)
    from . import reporting
    growth = reporting.list_growth(client, 12)
    top = max([g["total"] for g in growth] or [0]) or 1
    for g in growth:
        g["pct"] = round(100 * g["total"] / top)
    return render(request, "mailrocket/home.html", {"growth": growth,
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
        elif do == "brand":
            from .models import Brand
            b, _ = Brand.objects.get_or_create(client=client)
            b.logo = rdoc.safe_url(request.POST.get("logo", ""), allow_merge=False)
            try:
                b.logo_wp_id = int(request.POST.get("logo_wp_id") or 0)
            except ValueError:
                b.logo_wp_id = 0
            accent = request.POST.get("accent", "")
            b.style = rdoc.clean_style({"link": accent, "button": accent, "text": request.POST.get("text"), "heading": request.POST.get("heading"),
                                        "bg": request.POST.get("bg"), "font": request.POST.get("font"), "radius": request.POST.get("radius")})
            b.social = [{"net": k, "url": rdoc.safe_url(request.POST.get(f"social_{k}", ""), allow_merge=False)}
                        for k, _ in rdoc.NETWORKS if rdoc.safe_url(request.POST.get(f"social_{k}", ""), allow_merge=False)]
            b.review_url = rdoc.safe_url(request.POST.get("review_url", ""), allow_merge=False)
            b.save()
            messages.success(request, "Brand saved. New emails start with it; in an existing email use Style → Use the brand's style.")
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
    from .models import Brand
    brand = Brand.objects.filter(client=client).first()
    bstyle = rdoc.clean_style(brand.style if brand else {})
    social = {l["net"]: l["url"] for l in (brand.social if brand else [])}
    return render(request, "mailrocket/setup.html", {"site": site, "client": client, "st": st, "configured": ses.configured(),
                                                     "domains": SendingDomain.objects.filter(client=client), "brand": brand, "bstyle": bstyle,
                                                     "networks": [(k, l, social.get(k, "")) for k, l in rdoc.NETWORKS], "fonts": list(rdoc.FONTS),
                                                     "images_ready": bool(site) and wp_images.ready(site)})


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
    design = Design.objects.create(subject="", doc=rdoc.starter("blank", builder.brand_dict(client)))
    c = Campaign.objects.create(client=client, name=request.POST.get("name", "").strip()[:200] or "New email", design=design,
                                domain=SendingDomain.objects.filter(client=client, status=SendingDomain.VERIFIED).first())
    return redirect("email:campaign", campaign_id=c.id)


def _parse_when(raw):
    from datetime import datetime
    try:
        return timezone.make_aware(datetime.fromisoformat(raw))
    except (ValueError, TypeError):
        return None


@login_required
def campaign(request, campaign_id):
    from .tasks import send_campaign_task
    c = get_object_or_404(Campaign.objects.select_related("client", "design", "domain"), id=campaign_id)
    client, site = c.client, c.client.main
    editable = c.status in (Campaign.DRAFT, Campaign.SCHEDULED)
    if request.method == "POST":
        do = request.POST.get("do", "save")
        if editable:
            edit_design(c.design, request.POST, request.user)
            c.name = request.POST.get("name", c.name)[:200] or c.name
            if request.POST.get("audience") in dict(Campaign.AUDIENCES):
                c.audience = request.POST["audience"]
            c.tag = request.POST.get("tag", c.tag)[:60]
            if "rules" in request.POST:
                try:
                    c.rules = sending.clean_rules(json.loads(request.POST.get("rules") or "[]"))
                except ValueError:
                    pass
            did = request.POST.get("domain")
            if did:
                c.domain = SendingDomain.objects.filter(id=did, client=client).first()
            c.subject_b = request.POST.get("subject_b", c.subject_b)[:200] if request.POST.get("ab") == "1" else ""
            try:
                c.ab_pct = max(10, min(50, int(request.POST.get("ab_pct") or 20))) if c.subject_b else 0
                c.ab_hours = max(1, min(48, int(request.POST.get("ab_hours") or 4)))
            except ValueError:
                pass
            c.ab_metric = "clicks" if request.POST.get("ab_metric") == "clicks" else "opens"
            c.save()
        if do == "test":
            to = [e.strip() for e in (request.POST.get("test_to") or request.user.email or "").replace(";", ",").split(",") if e.strip()][:5]
            from django.core.validators import validate_email
            try:
                for e in to:
                    validate_email(e)
            except Exception:
                to = []
            if not to:
                messages.error(request, "Enter up to 5 email addresses for the test, separated by commas.")
            elif not c.domain or c.domain.status != SendingDomain.VERIFIED:
                messages.error(request, "Pick a verified sending domain first.")
            else:
                st, _ = Settings.objects.get_or_create(client=client)
                ctx = {"first_name": request.user.first_name, "name": request.user.get_full_name(), "email": to[0], "business": client.name,
                       "website": site.url if site else ""}
                compiled = rnd.compile_design(c.design, client.name, st.postal_address)
                sent = []
                for i, addr in enumerate(to):
                    variants = [("", None)] + ([(" B", c.subject_b)] if c.subject_b else [])
                    for label, subj in variants:
                        comp = (subj,) + tuple(compiled[1:]) if subj else compiled
                        subject, html, text = rnd.personalize(comp, ctx, base_url(request))
                        try:
                            ses.send(f"{c.domain.from_name or client.name} <{c.domain.from_address}>", addr, f"[Test{label}] " + subject, html, text,
                                     base_url(request), reply_to=c.domain.reply_to)
                            sent.append(addr)
                        except Exception as exc:
                            messages.error(request, f"Couldn't send the test to {addr}: {exc}")
                if sent:
                    messages.success(request, f"Test sent to {', '.join(sorted(set(sent)))}.")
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
            elif not list(rdoc.blocks(rdoc.of(c.design))):
                messages.error(request, "The email is empty.")
            elif c.audience == "custom" and not c.rules:
                messages.error(request, "Add at least one rule for a custom audience.")
            elif do == "schedule":
                when = _parse_when(request.POST.get("send_at", ""))
                if not when or when < timezone.now():
                    messages.error(request, "Pick a date and time in the future.")
                else:
                    c.send_at, c.status, c.approved_by = when, Campaign.SCHEDULED, request.user
                    c.save(update_fields=["send_at", "status", "approved_by"])
                    security.action(request, f"Email: scheduled campaign {c.name} for {client.name}")
                    messages.success(request, f"Scheduled for {timezone.localtime(c.send_at):%a %b %-d at %-I:%M %p}.")
            else:
                c.approved_by, c.status, c.heartbeat_at = request.user, Campaign.SENDING, timezone.now()
                c.save(update_fields=["approved_by", "status", "heartbeat_at"])
                send_campaign_task.delay(c.id, base_url(request))
                security.action(request, f"Email: sent campaign {c.name} for {client.name}")
                messages.success(request, "Sending now." + (f" First the A/B test to {c.ab_pct}%; the winner goes to everyone else after {c.ab_hours} hours." if c.subject_b else "")
                                 + " Numbers fill in as people open it.")
        elif do == "unschedule" and c.status == Campaign.SCHEDULED:
            c.status, c.send_at = Campaign.DRAFT, None
            c.save(update_fields=["status", "send_at"])
            messages.success(request, "Back to a draft. Nothing was sent.")
        elif do == "stop" and c.status in (Campaign.SENDING, Campaign.SCHEDULED):
            c.status = Campaign.STOPPED
            c.save(update_fields=["status"])
            messages.success(request, "Stopped. Anyone already sent to keeps theirs; nobody else gets it.")
        return redirect("email:campaign", campaign_id=c.id)
    stats = c.sends.aggregate(n=Count("id", filter=~Q(sent_at=None)), d=Count("id", filter=Q(delivered=True)), o=Count("id", filter=~Q(opened_at=None)),
                              k=Count("id", filter=~Q(clicked_at=None)), b=Count("id", filter=Q(bounced=True)), x=Count("id", filter=Q(complained=True)),
                              f=Count("id", filter=Q(sent_at=None, attempts__gte=sending.MAX_ATTEMPTS)))
    if stats["n"]:
        stats["open_pct"] = round(100 * stats["o"] / stats["n"])
        stats["click_pct"] = round(100 * stats["k"] / stats["n"])
        stats["ctor"] = round(100 * stats["k"] / stats["o"]) if stats["o"] else 0
        stats["unsubs"] = Subscription.objects.filter(client=client, status=Subscription.UNSUBSCRIBED, person__email_sends__campaign=c,
                                                      changed_at__gte=c.sent_at or c.created_at).count()
    from .models import Click
    links = list(Click.objects.filter(send__campaign=c).values("url").annotate(people=Count("send", distinct=True), n=Count("id")).order_by("-people")[:15])
    ab = sending.ab_result(c) if c.subject_b and c.ab_test_sent_at else None
    from .models import Campaign as C
    return render(request, "mailrocket/campaign.html", {
        "site": site, "client": client, "c": c, "design": c.design, "editable": editable,
        "audiences": Campaign.AUDIENCES, "domains": SendingDomain.objects.filter(client=client, status=SendingDomain.VERIFIED),
        "audience_n": len(sending.audience(c)), "stats": stats, "links": links, "ab": ab, "rules_def": sending.RULES,
        "rules_json": json.dumps(c.rules or []), "past": C.objects.filter(client=client).exclude(id=c.id).exclude(sent_at=None).order_by("-sent_at")[:30],
        "tags": sorted({t for tags in Subscription.objects.filter(client=client).values_list("tags", flat=True) for t in (tags or [])}),
        **builder_context(c.design, client, site),
    })


@login_required
@require_POST
def campaign_resend(request, campaign_id):
    """A copy for the people who didn't open it, with a new subject. A draft, so someone reviews it first."""
    from .models import Design
    c = get_object_or_404(Campaign.objects.select_related("client", "design"), id=campaign_id)
    if c.status != Campaign.SENT:
        messages.error(request, "Only a sent campaign can be resent.")
        return redirect("email:campaign", campaign_id=c.id)
    d = Design.objects.create(subject=c.design.subject, preheader=c.design.preheader, doc=rdoc.of(c.design))
    copy = Campaign.objects.create(client=c.client, name=f"{c.name} (to people who didn't open)"[:200], design=d, domain=c.domain,
                                   audience=c.audience, tag=c.tag, rules=c.rules, resend_of=c)
    messages.success(request, "Made a copy for the people who didn't open it. Give it a fresh subject line, then send it.")
    return redirect("email:campaign", campaign_id=copy.id)


@login_required
def automations(request, site_id):
    site, client = _client(site_id)
    if request.method == "POST":
        if request.POST.get("do") == "new":
            a = Automation.objects.create(client=client, name=request.POST.get("name", "").strip()[:200] or "Welcome series",
                                          trigger=request.POST.get("trigger") if request.POST.get("trigger") in dict(Automation.TRIGGERS) else "signup",
                                          domain=SendingDomain.objects.filter(client=client, status=SendingDomain.VERIFIED).first())
            AutomationStep.objects.create(automation=a, order=0, wait_days=0, design=Design.objects.create(
                subject="Welcome!", doc=rdoc.starter("welcome", builder.brand_dict(client))))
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
            edit_design(step.design, request.POST, request.user)
            try:
                step.wait_days = max(0, min(365, int(request.POST.get("wait_days", step.wait_days))))
            except ValueError:
                pass
            step.save(update_fields=["wait_days"])
        if do == "add_step":
            step = AutomationStep.objects.create(automation=a, order=len(steps), wait_days=3,
                                                 design=Design.objects.create(subject="", doc=rdoc.starter("blank", builder.brand_dict(client))))
        elif do == "del_step" and step and len(steps) > 1:
            from .models import Enrollment
            idx = [s_.id for s_ in steps].index(step.id)
            step.design.delete()
            # People part-way through keep their place: anyone due a later email moves back by one.
            Enrollment.objects.filter(automation=a, finished_at=None, next_step__gt=idx).update(next_step=models.F("next_step") - 1)
            for i, s_ in enumerate(a.steps.all()):
                if s_.order != i:
                    AutomationStep.objects.filter(id=s_.id).update(order=i)
            step = None
        return redirect(reverse("email:automation", args=[a.id]) + (f"?step={step.id}" if step else ""))
    return render(request, "mailrocket/automation.html", {
        "site": site, "client": client, "a": a, "steps": steps, "step": step, "design": step.design if step else None,
        "triggers": Automation.TRIGGERS, "domains": SendingDomain.objects.filter(client=client, status=SendingDomain.VERIFIED),
        **(builder_context(step.design, client, site) if step else {}),
        "sent": Send.objects.filter(step__automation=a).exclude(sent_at=None).count(),
        "step_stats": _step_stats(steps),
        "enrolled": a.enrollments.count(), "in_progress": a.enrollments.filter(finished_at=None).count(),
    })


def _step_stats(steps):
    """Per email in the series: sent, opened by people (not Apple's proxy), clicked."""
    from django.db.models import Q as Q_
    out = {}
    for st in steps:
        agg = Send.objects.filter(step=st).exclude(sent_at=None).aggregate(
            sent=Count("id"), opened=Count("id", filter=~Q_(opened_at=None) & Q_(machine_open=False)), clicked=Count("id", filter=~Q_(clicked_at=None)))
        agg["open_rate"] = round(100 * agg["opened"] / agg["sent"]) if agg["sent"] else None
        agg["click_rate"] = round(100 * agg["clicked"] / agg["sent"]) if agg["sent"] else None
        out[st.id] = agg
    return out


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


# ------------------------------------------------------------------ the email builder's endpoints (JSON)

def _design_for(request, design_id):
    from .models import Design
    design = get_object_or_404(Design, id=design_id)
    client = builder.client_of(design)
    if client is None:
        raise Http404
    return design, client


def _json(request):
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        return {}


@login_required
@require_POST
def design_save(request, design_id):
    design, client = _design_for(request, design_id)
    if not builder.editable(design):
        return JsonResponse({"error": "This email has started sending, so it can't change."}, status=409)
    data = _json(request)
    version = data.get("version") or ""
    if design.updated_at and version and design.updated_at.isoformat() != version and design.updated_by != request.user.get_username():
        return JsonResponse({"conflict": True, "by": design.updated_by,
                             "at": timezone.localtime(design.updated_at).strftime("%-I:%M %p")}, status=409)
    if "doc" in data:
        design.doc = rdoc.clean(data["doc"])
    if "subject" in data:
        design.subject = str(data["subject"])[:200]
    if "preheader" in data:
        design.preheader = str(data["preheader"])[:200]
    design.updated_by = request.user.get_username()
    design.save()
    return JsonResponse({"ok": True, "version": design.updated_at.isoformat(), "saved_at": timezone.localtime(design.updated_at).strftime("%-I:%M %p")})


@login_required
@require_POST
def design_preview(request, design_id):
    """Render exactly what would be sent (desktop or phone width is the browser's job), plus the checks."""
    from types import SimpleNamespace
    design, client = _design_for(request, design_id)
    data = _json(request)
    d = rdoc.clean(data["doc"]) if "doc" in data else rdoc.of(design)
    subject = str(data.get("subject", design.subject))[:200]
    pre = str(data.get("preheader", design.preheader))[:200]
    st, _ = Settings.objects.get_or_create(client=client)
    ctx = {"first_name": "Mary", "last_name": "Smith", "name": "Mary Smith", "email": "mary@example.com", "business": client.name,
           "website": client.main.url if client.main else ""}
    sid = data.get("as")
    if sid:
        sub = Subscription.objects.filter(id=sid, client=client).select_related("person").first()
        if sub:
            ctx = sending.context(sub.person, client)
    fake = SimpleNamespace(doc=d, blocks=[], subject=subject, preheader=pre)
    compiled = rnd.compile_design(fake, client.name, st.postal_address or "[postal address: add it in Email → Setup]")
    subj, html, text = rnd.personalize(compiled, ctx, "#unsubscribe")
    checks = builder.subject_checks(subject, pre) + builder.content_checks(d, html)
    if not st.postal_address:
        checks.insert(0, ("bad", "Add the business's postal address in Email → Setup. Every marketing email must show one."))
    if data.get("links"):
        checks += builder.link_checks(d)
    return JsonResponse({"subject": subj, "preheader": rnd.merge(pre, ctx), "html": html, "text": text, "kb": round(len(html.encode()) / 1024),
                         "checks": [{"state": s, "msg": m} for s, m in checks]})


@login_required
def design_templates(request, design_id):
    from .models import SavedTemplate
    design, client = _design_for(request, design_id)
    if request.method == "POST":
        if not builder.editable(design):
            return JsonResponse({"error": "This email has started sending, so it can't change."}, status=409)
        data = _json(request)
        if data.get("saved"):
            t = get_object_or_404(SavedTemplate, Q(client=client) | Q(client=None), id=data["saved"])
            return JsonResponse({"doc": rdoc.clean(t.doc), "subject": t.subject, "preheader": t.preheader})
        key = data.get("starter", "blank")
        if key not in dict((k, l) for k, l, _ in rdoc.STARTERS):
            return JsonResponse({"error": "Unknown template."}, status=400)
        return JsonResponse({"doc": rdoc.starter(key, builder.brand_dict(client))})
    saved = SavedTemplate.objects.filter(Q(client=client) | Q(client=None))
    return JsonResponse({"starters": [{"key": k, "name": l, "about": a} for k, l, a in rdoc.STARTERS],
                         "saved": [{"id": t.id, "name": t.name, "shared": t.client_id is None, "by": t.created_by} for t in saved]})


@login_required
@require_POST
def template_save(request, design_id):
    from .models import SavedTemplate
    design, client = _design_for(request, design_id)
    data = _json(request)
    name = str(data.get("name", "")).strip()[:120]
    if not name:
        return JsonResponse({"error": "Give it a name."}, status=400)
    shared = bool(data.get("shared")) and request.user.is_staff
    t = SavedTemplate.objects.create(client=None if shared else client, name=name, subject=design.subject, preheader=design.preheader,
                                     doc=rdoc.of(design), created_by=request.user.get_username())
    return JsonResponse({"id": t.id, "name": t.name, "shared": shared})


@login_required
@require_POST
def section_save(request, design_id):
    from .models import SavedSection
    design, client = _design_for(request, design_id)
    data = _json(request)
    name = str(data.get("name", "")).strip()[:120]
    row = rdoc.clean_row(data.get("row"))
    if not name or not row:
        return JsonResponse({"error": "Give the section a name."}, status=400)
    shared = bool(data.get("shared")) and request.user.is_staff
    s = SavedSection.objects.create(client=None if shared else client, name=name, row=row, created_by=request.user.get_username())
    return JsonResponse({"id": s.id, "name": s.name, "row": s.row, "shared": shared})


def builder_context(design, client, site):
    from .models import SavedSection
    st, _ = Settings.objects.get_or_create(client=client)
    sections = [{"id": s.id, "name": s.name, "row": s.row, "shared": s.client_id is None}
                for s in SavedSection.objects.filter(Q(client=client) | Q(client=None))]
    images_site = site.id if site and wp_images.ready(site) else None
    return {
        "builder": {
            "design": design.id, "doc": rdoc.of(design), "subject": design.subject, "preheader": design.preheader,
            "version": design.updated_at.isoformat() if design.updated_at else "", "site": images_site,
            "brand": builder.brand_dict(client), "sections": sections, "mergeTags": rnd.TAGS,
            "footer": f"{client.name} · {st.postal_address or '[postal address]'} · Unsubscribe",
            "editable": builder.editable(design), "fresh": not design.updated_by,
            "urls": {"save": reverse("email:design_save", args=[design.id]), "preview": reverse("email:design_preview", args=[design.id]),
                     "templates": reverse("email:design_templates", args=[design.id]), "saveTemplate": reverse("email:template_save", args=[design.id]),
                     "saveSection": reverse("email:section_save", args=[design.id])},
        },
    }


# ------------------------------------------------------------------ reports

SHOWS = [("all", "Everyone"), ("opened", "Opened"), ("clicked", "Clicked"), ("not_opened", "Didn't open"), ("bounced", "Bounced"), ("spam", "Marked as spam")]


@login_required
def campaign_report(request, campaign_id):
    from types import SimpleNamespace
    from . import reporting
    c = get_object_or_404(Campaign.objects.select_related("client", "design"), id=campaign_id)
    client, site = c.client, c.client.main
    show = request.GET.get("show", "all")
    if request.method == "POST" and request.POST.get("do") == "tag":
        tag = " ".join(request.POST.get("tag", "").split())[:60]
        if tag:
            people = list(reporting.recipients(c, request.POST.get("show", "all")).values_list("person_id", flat=True))
            n = 0
            for sub in Subscription.objects.filter(client=client, person_id__in=people):
                if tag.lower() not in [t.lower() for t in sub.tags or []]:
                    sub.tags = (sub.tags or []) + [tag]
                    sub.save(update_fields=["tags"])
                    n += 1
            messages.success(request, f"Tagged {n} subscriber{'s' if n != 1 else ''} “{tag}”. Send them a follow-up with a campaign to that tag.")
        return redirect(reverse("email:report", args=[c.id]) + f"?show={request.POST.get('show', 'all')}")
    rows = reporting.recipients(c, show)
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{c.name[:40]} - {show}.csv"'
        w = csv.writer(resp)
        w.writerow(["Name", "Email", "Sent", "Opened", "Clicked", "Clicks", "Mail app", "Device", "Bounced", "Spam"])
        for s in rows[:50000]:
            w.writerow([s.person.name, s.person.email, s.sent_at and timezone.localtime(s.sent_at).strftime("%Y-%m-%d %H:%M"),
                        s.opened_at and timezone.localtime(s.opened_at).strftime("%Y-%m-%d %H:%M"),
                        s.clicked_at and timezone.localtime(s.clicked_at).strftime("%Y-%m-%d %H:%M"), s.click_count, s.mail_app, s.device,
                        "yes" if s.bounced else "", "yes" if s.complained else ""])
        return resp
    r = reporting.campaign(c)
    peak = max([h["opens"] + h["clicks"] for h in r["hours"]] or [0]) or 1
    for h in r["hours"]:
        h["o_pct"], h["c_pct"] = round(100 * h["opens"] / peak), round(100 * h["clicks"] / peak)
    st, _ = Settings.objects.get_or_create(client=client)
    compiled = rnd.compile_design(c.design, client.name, st.postal_address or "")
    _, html, _ = rnd.personalize(compiled, {"first_name": "Mary", "name": "Mary Smith", "business": client.name, "website": site.url if site else ""}, "#")
    apps_total = sum(n for _, n in r["apps"]) or 1
    return render(request, "mailrocket/report.html", {
        "site": site, "client": client, "c": c, "r": r, "show": show, "shows": SHOWS, "rows": rows[:300], "rows_n": rows.count(),
        "map_html": reporting.click_map(html, r["links"], r["sent"]), "apps_total": apps_total,
        "ab": sending.ab_result(c) if c.subject_b and c.ab_test_sent_at else None,
    })


@login_required
def subscriber(request, sub_id):
    s = get_object_or_404(Subscription.objects.select_related("person", "client"), id=sub_id)
    client, site = s.client, s.client.main
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "tags":
            tags = []
            for t in request.POST.get("tags", "").split(","):
                t = " ".join(t.split())[:60]
                if t and t.lower() not in [x.lower() for x in tags]:
                    tags.append(t)
            s.tags = tags[:30]
            s.save(update_fields=["tags"])
            messages.success(request, "Tags saved.")
        elif do == "unsubscribe" and s.status == Subscription.SUBSCRIBED:
            s.status = Subscription.UNSUBSCRIBED
            s.save(update_fields=["status", "changed_at"])
            messages.success(request, "Unsubscribed. They won't get marketing email from this business again.")
        return redirect("email:subscriber", sub_id=s.id)
    sends = Send.objects.filter(client=client, person=s.person).select_related("campaign", "step__automation").order_by("-sent_at")[:100]
    return render(request, "mailrocket/subscriber.html", {"site": site, "client": client, "s": s, "p": s.person, "sends": sends,
                                                          "opens": sum(1 for x in sends if x.opened_at and not x.machine_open),
                                                          "clicks": sum(1 for x in sends if x.clicked_at)})
