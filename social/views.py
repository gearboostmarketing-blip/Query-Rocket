import secrets
from datetime import datetime, time

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import conf, security
from core.crypto import encrypt
from core.models import Site
from core.views_settings import staff_required

from . import platforms, publish
from .models import Account, Publication


def _client(site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    if not site.client_id:
        raise Http404
    return site.client_main, site.client


def _redirect_uri(request, which):
    return request.build_absolute_uri(reverse(f"social:{which}_callback"))


@login_required
def accounts(request, site_id):
    site, client = _client(site_id)
    publish.gbp_account(client)
    if request.method == "POST":
        if not request.user.is_staff:
            raise Http404
        do = request.POST.get("do")
        if do == "remove":
            Account.objects.filter(id=request.POST.get("id"), client=client).delete()
            messages.success(request, "Disconnected.")
        elif do == "pick":
            picks = request.session.get("social_picks") or {}
            if picks.get("client") != client.id:
                messages.error(request, "That sign-in expired. Connect again.")
            else:
                chosen = set(request.POST.getlist("choice"))
                made = 0
                for c in picks.get("choices", []):
                    if c["key"] in chosen:
                        Account.objects.update_or_create(client=client, platform=c["platform"], external_id=c["id"], defaults={
                            "name": c["name"][:200], "token_enc": c["token"], "connected_by": request.user.get_username(), "error": "",
                            "expires_at": timezone.now() + timezone.timedelta(seconds=c["expires"]) if c.get("expires") else None})
                        made += 1
                request.session.pop("social_picks", None)
                security.action(request, f"Social: connected {made} account(s) for {client.name}")
                messages.success(request, f"Connected {made}.")
        return redirect("social:accounts", site_id=site.id)
    picks = request.session.get("social_picks") if (request.session.get("social_picks") or {}).get("client") == client.id else None
    return render(request, "social/accounts.html", {
        "site": site, "client": client, "accounts": Account.objects.filter(client=client), "picks": picks,
        "meta_ready": bool(conf.get("META_APP_ID") and conf.get("META_APP_SECRET")),
        "li_ready": bool(conf.get("LINKEDIN_CLIENT_ID") and conf.get("LINKEDIN_CLIENT_SECRET")),
    })


@login_required
@staff_required
def connect(request, site_id, which):
    site, client = _client(site_id)
    state = secrets.token_urlsafe(24)
    request.session["social_oauth"] = {"state": state, "site": site.id, "client": client.id}
    if which == "meta":
        return redirect(platforms.meta_auth_url(_redirect_uri(request, "meta"), state))
    if which == "linkedin":
        return redirect(platforms.linkedin_auth_url(_redirect_uri(request, "linkedin"), state))
    raise Http404


def _callback(request, which):
    info = request.session.pop("social_oauth", None) or {}
    if not info or request.GET.get("state") != info.get("state"):
        messages.error(request, "That sign-in expired. Try connecting again.")
        return redirect("social:home")
    site_id = info["site"]
    if request.GET.get("error"):
        messages.error(request, f"Sign-in was cancelled ({request.GET.get('error_description') or request.GET['error']}).")
        return redirect("social:accounts", site_id=site_id)
    choices = []
    try:
        if which == "meta":
            for pid, name, token, ig, igname in platforms.meta_pages(request.GET.get("code", ""), _redirect_uri(request, "meta")):
                choices.append({"key": f"fb{pid}", "platform": "facebook", "id": pid, "name": name, "token": encrypt(token)})
                if ig:
                    choices.append({"key": f"ig{ig}", "platform": "instagram", "id": ig, "name": f"@{igname}" if igname else name, "token": encrypt(token)})
        else:
            token, expires, targets = platforms.linkedin_targets(request.GET.get("code", ""), _redirect_uri(request, "linkedin"))
            for urn, name in targets:
                choices.append({"key": urn, "platform": "linkedin", "id": urn, "name": name, "token": encrypt(token), "expires": expires})
    except platforms.PublishError as exc:
        messages.error(request, str(exc))
        return redirect("social:accounts", site_id=site_id)
    request.session["social_picks"] = {"client": info["client"], "choices": choices}
    messages.info(request, "Pick which of these belong to this client.")
    return redirect("social:accounts", site_id=site_id)


@login_required
@staff_required
def meta_callback(request):
    return _callback(request, "meta")


@login_required
@staff_required
def linkedin_callback(request):
    return _callback(request, "linkedin")


@login_required
@require_POST
def queue(request, item_id):
    """From a calendar item: schedule it to the chosen accounts. Approved items only."""
    from content.models import Item
    it = get_object_or_404(Item.objects.select_related("client"), id=item_id)
    if not it.is_done:
        messages.error(request, "Approve it first. Only approved posts are published.")
        return redirect("social:post", item_id=it.id)
    raw = request.POST.get("when", "")
    try:
        when = timezone.make_aware(datetime.fromisoformat(raw)) if raw else timezone.make_aware(datetime.combine(it.due, time(10, 0)))
    except ValueError:
        when = timezone.now()
    made = 0
    for acct in Account.objects.filter(client=it.client, id__in=request.POST.getlist("accounts")):
        _, new = Publication.objects.get_or_create(item=it, account=acct, defaults={
            "scheduled_at": max(when, timezone.now()), "image_url": (it.featured or {}).get("url", "")[:1000],
            "link_url": it.link[:1000], "queued_by": request.user.get_username()})
        made += int(new)
    if not made and not request.POST.getlist("accounts"):
        messages.error(request, "Tick at least one account.")
    else:
        messages.success(request, f"Scheduled for {made} account{'s' if made != 1 else ''}, {timezone.localtime(max(when, timezone.now())):%b %-d at %-I:%M %p}." if made else "Already scheduled there.")
    return redirect("social:post", item_id=it.id)


@login_required
def queue_page(request, site_id):
    site, client = _client(site_id)
    if request.method == "POST":
        pub = get_object_or_404(Publication, id=request.POST.get("id"), account__client=client)
        if request.POST.get("do") == "retry" and pub.status == Publication.FAILED:
            pub.status, pub.attempts, pub.error, pub.scheduled_at = Publication.QUEUED, 0, "", timezone.now()
            pub.save()
        elif request.POST.get("do") == "cancel" and pub.status == Publication.QUEUED:
            pub.delete()
        return redirect("social:queue", site_id=site.id)
    pubs = Publication.objects.filter(account__client=client).select_related("item", "account").order_by("-scheduled_at")[:150]
    return render(request, "social/queue.html", {"site": site, "client": client, "pubs": pubs})


# ------------------------------------------------------------------ Post Rocket's own calendar and composer

LIMITS = {"facebook": 63206, "instagram": 2200, "linkedin": 3000, "gbp": 1500}


def _social_clients():
    from core.models import Client
    return [c for c in Client.objects.all() if "social" in (c.areas or [])]


@login_required
def home(request):
    """Every client's posts: what's going out, what failed, what just went out."""
    pubs = Publication.objects.select_related("item", "account", "account__client").order_by("-scheduled_at")
    show = request.GET.get("show", "upcoming")
    if show == "failed":
        pubs = pubs.filter(status=Publication.FAILED)
    elif show == "published":
        pubs = pubs.filter(status=Publication.PUBLISHED)
    else:
        pubs = pubs.filter(status__in=(Publication.QUEUED, "sending")).order_by("scheduled_at")
    from content.models import Item
    clients = []
    for c in _social_clients():
        accts = Account.objects.filter(client=c).count()
        waiting = Item.objects.filter(client=c, kind__in=("social", "gbp"), status__in=("review",)).count()
        clients.append({"client": c, "site": c.main, "accounts": accts, "waiting": waiting})
    return render(request, "social/home.html", {"pubs": pubs[:200], "show": show, "clients": clients,
                                                "failed": Publication.objects.filter(status=Publication.FAILED).count()})


@login_required
def calendar_view(request, site_id=None):
    from content import calendars, slots
    month = calendars.month_of(request)
    site = client = None
    if site_id:
        site, client = _client(site_id)
        clients = [client]
        if month >= timezone.localdate().replace(day=1):
            slots.sync_client(client, [month])
    else:
        clients = _social_clients()
    cal = calendars.build(request, clients, calendars.SOCIAL_KINDS, month, meetings=False)
    progress = []
    if client:
        for cid, (done, total, what) in slots.progress(client, month, kinds=calendars.SOCIAL_KINDS).items():
            progress.append({"what": what, "done": done, "total": total, "pct": round(100 * done / total) if total else 0})
    return render(request, "social/calendar.html", {"site": site, "client": client, "all": not site_id, "progress": progress,
                                                    "new_url": reverse("social:new", args=[site.id]) if site else "", **cal})


@login_required
@require_POST
def new_post(request, site_id):
    from datetime import date as _date
    from content.models import Item
    site, client = _client(site_id)
    kind = "gbp" if request.POST.get("kind") == "gbp" else "social"
    try:
        due = _date.fromisoformat(request.POST.get("due", ""))
    except ValueError:
        due = timezone.localdate()
    it = Item.objects.create(client=client, kind=kind, platform=request.POST.get("platform", "")[:20] if kind == "social" else "",
                             title=request.POST.get("title", "").strip()[:300], due=due, assignee=request.user, updated_by=request.user.get_username())
    return redirect("social:post", item_id=it.id)


@login_required
@require_POST
def move(request, item_id):
    from datetime import date as _date
    from django.http import HttpResponse
    from content.models import Item
    it = get_object_or_404(Item, id=item_id, kind__in=("social", "gbp"))
    try:
        it.due = _date.fromisoformat(request.POST.get("due", ""))
    except ValueError:
        return HttpResponse("bad date", status=400)
    it.updated_by = request.user.get_username()
    it.save(update_fields=["due", "updated_by", "updated_at"])
    return HttpResponse("ok")


@login_required
def post(request, item_id):
    """The composer: write once, see it as each platform will show it, then schedule it to the client's accounts."""
    import json
    from datetime import date as _date
    from django.contrib.auth.models import User
    from content import slots, writer
    from content.models import Item
    from core import ai, wp_images
    it = get_object_or_404(Item.objects.select_related("client", "assignee"), id=item_id)
    if it.kind not in ("social", "gbp"):
        return redirect("content:item", item_id=it.id)
    client, site = it.client, it.client.main
    if request.method == "POST":
        do = request.POST.get("do", "save")
        before = it.status
        it.title = request.POST.get("title", it.title).strip()[:300]
        it.body = request.POST.get("body", it.body)[:63000]
        it.body_format = "md"
        it.brief = request.POST.get("brief", it.brief)
        if request.POST.get("kind") in ("social", "gbp"):
            it.kind = request.POST["kind"]
        it.platform = request.POST.get("platform", it.platform)[:20] if it.kind == "social" else ""
        it.link = rdoc_safe(request.POST.get("link", it.link))
        try:
            fe = json.loads(request.POST.get("featured") or "{}")
            it.featured = {"id": int(fe["id"]), "url": str(fe.get("url", ""))[:1000], "alt": str(fe.get("alt", ""))[:300]} if fe.get("id") else {}
        except (ValueError, KeyError, TypeError):
            pass
        try:
            it.due = _date.fromisoformat(request.POST.get("due", "")) if request.POST.get("due") else it.due
        except ValueError:
            pass
        uid = request.POST.get("assignee")
        if uid is not None:
            it.assignee = User.objects.filter(id=uid, is_active=True).first() if uid else None
        if request.POST.get("status") in dict(Item.STATUSES):
            it.status = request.POST["status"]
        if do == "draft":
            if not ai.ai_enabled():
                messages.error(request, "Add the Anthropic key in Master setup first.")
            else:
                try:
                    title, body = writer.draft(it)
                    it.title, it.body = it.title or title, body
                    if it.status == Item.IDEA:
                        it.status = Item.DRAFT
                    messages.success(request, "Drafted. Read it, make it sound like them, then mark it ready for review.")
                except Exception as exc:
                    messages.error(request, ai.explain_error(exc))
        it.updated_by = request.user.get_username()
        it.save()
        if it.status != before:
            slots.tick_checklist(client, it.due.replace(day=1))
        return redirect("social:post", item_id=it.id)
    publish.gbp_account(client)
    wanted = ["gbp"] if it.kind == "gbp" else ["facebook", "instagram", "linkedin"]
    accts = list(Account.objects.filter(client=client, platform__in=wanted))
    return render(request, "social/post.html", {
        "site": site, "client": client, "it": it, "accounts": accts, "pubs": list(it.publications.select_related("account")),
        "statuses": Item.STATUSES, "people": User.objects.filter(is_active=True).order_by("first_name", "username"),
        "limits": LIMITS, "featured_json": json.dumps(it.featured or {}), "ai_on": ai.ai_enabled(),
        "images_ready": bool(site) and wp_images.ready(site),
    })


def rdoc_safe(u):
    from mailrocket.doc import safe_url
    return safe_url(u, allow_merge=False)
