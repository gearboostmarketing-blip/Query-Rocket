from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.mail import EmailMessage
from django.db.models import Avg, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import ai, conf, security
from core.google import GoogleError
from core.models import GoogleAccount, Site
from core.views_settings import staff_required

from . import gbp, sync
from . import asking, widget
from .models import GbpDaily, GbpLink, Review, ReviewRequest

REPLY_TOOL = {"name": "write_reply", "description": "A reply to a Google review, posted publicly by the business.",
              "input_schema": {"type": "object", "properties": {"reply": {"type": "string"}}, "required": ["reply"]}}


def _client(site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    if not site.client_id:
        raise Http404
    return site.client_main, site.client


def review_link(client):
    link = GbpLink.objects.filter(client=client).first()
    if link and link.review_link:
        return link.review_link
    main = client.main
    return f"https://search.google.com/local/writereview?placeid={main.place_id}" if main and main.place_id else ""


def draft_reply(review, client):
    phone = ""
    try:
        from crm.models import PhoneSettings
        ps = PhoneSettings.objects.filter(client=client).first()
        phone = ps.business_number if ps else ""
    except ImportError:
        pass
    system = ("You write replies to Google reviews for a small local business, in its owner's voice: warm, plain, short "
              "(2 to 4 sentences), specific to what the reviewer said. Never offer discounts or gifts for reviews. Never "
              "argue or share private details. For 1 to 3 stars: thank them, apologise for the experience without admitting "
              "fault in detail, and invite them to call" + (f" {phone}" if phone else "") + " so it can be put right. "
              "Use the reviewer's first name if they gave one. No hashtags, no emoji.")
    prompt = f"Business: {client.name}\nReviewer: {review.author}\nStars: {review.rating}\nReview: {review.text or '(no text)'}"
    out = ai._call_tool(conf.get("AI_MODEL_CLASSIFY"), system, prompt, REPLY_TOOL, max_tokens=400)
    return str(out.get("reply", "")).strip()[:1500]


@login_required
def reviews(request, site_id):
    site, client = _client(site_id)
    link = GbpLink.objects.filter(client=client).select_related("account").first()
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "refresh" and link:
            err = sync.sync(link)
            (messages.error if err else messages.success)(request, err or "Up to date with Google.")
        elif do in ("draft", "post"):
            r = get_object_or_404(Review, id=request.POST.get("review"), client=client)
            if do == "draft":
                if not ai.ai_enabled():
                    messages.error(request, "Add the Anthropic key in Master setup first.")
                else:
                    try:
                        r.draft = draft_reply(r, client)
                        r.save(update_fields=["draft"])
                    except Exception as exc:
                        messages.error(request, ai.explain_error(exc))
            else:
                text = request.POST.get("text", "").strip()
                if not text:
                    messages.error(request, "Write the reply first.")
                elif not link or not link.location_name:
                    messages.error(request, "Connect the client's Google Business Profile first.")
                else:
                    try:
                        gbp.reply(link.account, link.account_name, link.location_name, r.review_id, text)
                        r.reply, r.replied_at, r.replied_by = text, timezone.now(), request.user
                        r.save(update_fields=["reply", "replied_at", "replied_by"])
                        security.action(request, f"Local: replied to a {r.rating}-star review for {client.name}")
                        messages.success(request, "Reply posted on Google.")
                    except GoogleError as exc:
                        messages.error(request, str(exc))
        return redirect(reverse("local:reviews", args=[site.id]) + (f"?show={request.GET.get('show')}" if request.GET.get("show") else ""))
    qs = Review.objects.filter(client=client)
    show = request.GET.get("show", "open")
    items = qs.filter(reply="") if show == "open" else qs
    since = timezone.now() - timedelta(days=90)
    recent = qs.filter(created_at__gte=since)
    return render(request, "localrocket/reviews.html", {
        "site": site, "client": client, "link": link, "reviews": items[:100], "show": show,
        "open_n": qs.filter(reply="").count(), "recent_n": recent.count(),
        "recent_avg": recent.aggregate(a=Avg("rating"))["a"], "review_link": review_link(client),
    })


@login_required
def profile(request, site_id):
    site, client = _client(site_id)
    link = GbpLink.objects.filter(client=client).select_related("account").first()
    choices, accounts = [], list(GoogleAccount.objects.filter(can_manage_gbp=True))
    if request.method == "POST":
        if not request.user.is_staff:
            raise Http404
        do = request.POST.get("do")
        if do == "pick":
            acct = get_object_or_404(GoogleAccount, id=request.POST.get("account"), can_manage_gbp=True)
            parts = request.POST.get("location", "").split("|")
            if len(parts) < 3:
                messages.error(request, "Pick a profile.")
            else:
                link, _ = GbpLink.objects.get_or_create(client=client)
                link.account, link.account_name, link.location_name, link.title = acct, parts[0], parts[1], parts[2][:300]
                link.review_link = parts[3] if len(parts) > 3 else ""
                link.save()
                err = sync.sync(link, days=90)
                (messages.error if err else messages.success)(request, err or f"Linked {link.title}. Pulled 90 days of numbers and the reviews.")
        elif do == "sync" and link:
            err = sync.sync(link)
            (messages.error if err else messages.success)(request, err or "Up to date with Google.")
        elif do == "unlink" and link:
            link.delete()
            messages.success(request, "Unlinked. Stored numbers and reviews stay.")
        return redirect("local:profile", site_id=site.id)
    if request.GET.get("find") == "1" and accounts:
        for acct in accounts:
            try:
                choices += [(acct, loc) for loc in gbp.locations(acct)]
            except GoogleError as exc:
                messages.error(request, f"{acct.email}: {exc}")
    end = timezone.localdate() - timedelta(days=1)
    start = end - timedelta(days=29)
    totals = GbpDaily.objects.filter(client=client, date__gte=start, date__lte=end).aggregate(
        views=Sum("views"), calls=Sum("calls"), directions=Sum("directions"), website=Sum("website"))
    return render(request, "localrocket/profile.html", {
        "site": site, "client": client, "link": link, "accounts": accounts, "choices": choices, "totals": totals,
        "connect_url": reverse("google_connect") + f"?gbp=1&site={site.id}",
    })


@login_required
@require_POST
def ask_review(request, lead_id):
    """Ask a won customer for a Google review, by email or text. A person decides; nobody is asked twice by accident."""
    from crm.models import Lead
    lead = get_object_or_404(Lead.objects.select_related("person", "client"), id=lead_id)
    try:
        asking.ask(lead, "text" if request.POST.get("channel") == "text" else "email", request.user, again=request.POST.get("again") == "1")
        messages.success(request, f"Asked {lead.person} for a review.")
    except asking.CantAsk as exc:
        messages.error(request, str(exc))
    except Exception as exc:
        messages.error(request, f"Couldn't send: {exc}")
    nxt = request.POST.get("next", "")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else reverse("crm:lead", args=[lead.id]))


@login_required
def review_requests(request, site_id):
    site, client = _client(site_id)
    s = asking.settings_for(client)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "message":
            msg = request.POST.get("message", "").strip()[:1000]
            if "{link}" not in msg:
                messages.error(request, "Keep {link} in the message: it's where the review link goes.")
            else:
                s.message, s.email_subject = msg, request.POST.get("email_subject", "").strip()[:150] or s.email_subject
                s.save(update_fields=["message", "email_subject"])
                messages.success(request, "Saved.")
        elif do == "widget":
            s.widget_on = request.POST.get("widget_on") == "1"
            try:
                s.widget_min_stars = max(1, min(5, int(request.POST.get("min_stars") or 4)))
                s.widget_count = max(1, min(20, int(request.POST.get("count") or 6)))
            except ValueError:
                pass
            s.save()
            err = widget.push(client)
            (messages.error if err else messages.success)(request, err or ("Reviews sent to the website. Add [query_rocket_reviews] to any page." if s.widget_on else "Widget off."))
        return redirect("local:requests", site_id=site.id)
    history = list(ReviewRequest.objects.filter(client=client).select_related("person", "sent_by").order_by("-sent_at")[:100])
    for r in history:
        r.review = asking.reviewed_after(r)
    got = sum(1 for r in history if r.review)
    return render(request, "localrocket/requests.html", {
        "site": site, "client": client, "s": s, "queue": asking.to_ask(client), "history": history, "got": got,
        "link": asking.link_for(client), "sample": asking.text_for(type("L", (), {"client": client, "person": type("P", (), {"name": "Mary Smith"})()})())[1] if asking.link_for(client) else "",
    })


# ------------------------------------------------------------------ listings

@login_required
def listings_page(request, site_id):
    from crm import hours as hours_
    from . import listings
    from .models import Listing
    site, client = _client(site_id)
    info = listings.info_for(client)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "info":
            for f in ("name", "street", "street2", "city", "region", "postal", "phone", "email", "category"):
                setattr(info, f, request.POST.get(f, "").strip()[:200])
            info.name = info.name or client.name
            web = request.POST.get("website", "").strip()
            info.website = web if web.startswith(("http://", "https://")) or not web else f"https://{web}"
            info.description = request.POST.get("description", "").strip()[:750]
            info.service_area = request.POST.get("service_area") == "1"
            info.hours = hours_.from_post(request.POST)
            info.updated_by = (request.user.get_full_name() or request.user.username)[:150]
            info.save()
            messages.success(request, "Saved. Check the listings again to compare.")
        elif do == "check":
            listings.check_all(client)
            messages.success(request, "Checked every listing.")
        elif do in ("add", "url"):
            key = request.POST.get("directory")
            if key in listings.DIRECTORIES:
                url = request.POST.get("url", "").strip()[:500]
                row, _ = Listing.objects.get_or_create(client=client, directory=key)
                if url and url.startswith(("http://", "https://")):
                    row.url = url
                    row.save(update_fields=["url"])
                    listings.check(row)
        elif do in ("ok", "fix", "missing"):
            row = Listing.objects.filter(client=client, id=request.POST.get("id")).first()
            if row:
                row.status = {"ok": Listing.MATCH, "fix": Listing.MISMATCH, "missing": Listing.MISSING}[do]
                row.checked_at, row.checked_by = timezone.now(), (request.user.get_full_name() or request.user.username)[:150]
                row.note = request.POST.get("note", "")[:300]
                if do == "ok":
                    row.issues = []
                row.save()
        elif do == "remove":
            Listing.objects.filter(client=client, id=request.POST.get("id")).exclude(directory__in=listings.CORE).delete()
        elif do == "google":
            err = listings.send_to_google(client)
            (messages.error if err else messages.success)(request, err or "Sent to Google. Changes can take a few minutes to show (Google sometimes reviews them first).")
            if not err:
                row = Listing.objects.filter(client=client, directory="google").first()
                if row:
                    listings.check(row)
        elif do == "website":
            err = listings.send_to_website(client)
            (messages.error if err else messages.success)(request, err or "The website now tells search engines the business details (schema).")
        return redirect(reverse("local:listings", args=[site.id]) + request.POST.get("anchor", ""))
    rows = list(listings.ensure_listings(client))
    have = {r.directory for r in rows}
    groups = []
    for kind, label in listings.KINDS.items():
        items = [(r, listings.DIRECTORIES[r.directory]) for r in rows if listings.DIRECTORIES.get(r.directory, ("", ""))[1] == kind]
        if items:
            groups.append((label, items))
    return render(request, "localrocket/listings.html", {
        "site": site, "client": client, "info": info, "groups": groups, "score": listings.score(client),
        "hours": hours_.rows(info.hours), "hours_text": hours_.summary(info.hours),
        "addable": [(k, v[0], listings.KINDS[v[1]]) for k, v in listings.DIRECTORIES.items() if k not in have],
        "counts": {s: sum(1 for r in rows if r.status == s) for s in ("match", "mismatch", "missing", "manual", "error", "unchecked")}})
