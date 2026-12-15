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
    """Ask a won customer for a Google review, by email or text. Once per person."""
    from crm.models import Lead
    from crm import leads as crm_leads
    from crm.models import Activity, PhoneSettings, TrackingNumber
    lead = get_object_or_404(Lead.objects.select_related("person", "client"), id=lead_id)
    p, client = lead.person, lead.client
    back = redirect("crm:lead", lead_id=lead.id)
    url = review_link(client)
    if not url:
        messages.error(request, "Link the client's Google Business Profile (Local → Profile) so there's a review link to send.")
        return back
    if ReviewRequest.objects.filter(person=p).exists() and request.POST.get("again") != "1":
        messages.info(request, f"{p} was already asked for a review.")
        return back
    first = (p.name or "").split(" ")[0]
    text = (f"Hi{(' ' + first) if first else ''}, thank you for choosing {client.name}! If you have a minute, a quick Google "
            f"review would mean a lot to us: {url}")
    channel = request.POST.get("channel", "email")
    try:
        if channel == "text":
            from crm import twilio
            ps = PhoneSettings.objects.filter(client=client).first()
            tn = TrackingNumber.objects.filter(client=client, active=True).first()
            if not (p.phone and ps and ps.texting_registered and tn):
                messages.error(request, "Texting needs their phone number, a tracking number, and registered texting (CRM → Setup).")
                return back
            twilio.send_text(tn.number, twilio.e164(p.phone), text)
        else:
            if not p.email:
                messages.error(request, "There's no email address for them.")
                return back
            EmailMessage(f"Thank you from {client.name}", text, conf.get("DEFAULT_FROM_EMAIL"), [p.email],
                         connection=conf.mail_connection()).send()
    except Exception as exc:
        messages.error(request, f"Couldn't send: {exc}")
        return back
    ReviewRequest.objects.create(client=client, person=p, channel=channel, sent_by=request.user)
    crm_leads.log(p, Activity.TEXT if channel == "text" else Activity.EMAIL, "Asked for a Google review", lead=lead, by=request.user)
    messages.success(request, f"Asked {p} for a review by {channel}.")
    return back
