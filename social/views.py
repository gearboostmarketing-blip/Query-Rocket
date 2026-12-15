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
        return redirect("dashboard")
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
        return redirect("content:item", item_id=it.id)
    raw = request.POST.get("when", "")
    try:
        when = timezone.make_aware(datetime.fromisoformat(raw)) if raw else timezone.make_aware(datetime.combine(it.due, time(10, 0)))
    except ValueError:
        when = timezone.now()
    made = 0
    for acct in Account.objects.filter(client=it.client, id__in=request.POST.getlist("accounts")):
        _, new = Publication.objects.get_or_create(item=it, account=acct, defaults={
            "scheduled_at": max(when, timezone.now()), "image_url": request.POST.get("image", "")[:1000],
            "link_url": request.POST.get("link", "")[:1000], "queued_by": request.user.get_username()})
        made += int(new)
    messages.success(request, f"Scheduled for {made} account{'s' if made != 1 else ''}, {timezone.localtime(max(when, timezone.now())):%b %-d at %-I:%M %p}." if made else "Already scheduled there.")
    return redirect("content:item", item_id=it.id)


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
