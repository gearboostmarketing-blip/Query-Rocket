import calendar
import json
import secrets
from datetime import date, datetime, time, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import ai, connector, wp_images
from core.models import Client, Site

from . import calendars, editing, html, md, pdf, slots, writer
from .models import Item, Meeting, Revision
from .templates_lib import TEMPLATES, for_kind

WP_MIN = "1.5.0"
KIND_CLASS = {"blog": "k-blog", "page": "k-page", "gbp": "k-gbp", "social": "k-social", "email": "k-email", "magnet": "k-magnet",
              "video": "k-video", "other": "k-other"}


def _client(site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    if not site.client_id:
        raise Http404
    return site.client_main, site.client


def _month(request):
    try:
        y, m = (int(x) for x in request.GET.get("m", "").split("-")[:2])
        return date(y, m, 1)
    except ValueError:
        return timezone.localdate().replace(day=1)


def meeting_dates(meeting, start, end):
    """Every occurrence of a recurring meeting between two dates."""
    out, d = [], meeting.first
    step = {"weekly": 7, "biweekly": 14}.get(meeting.repeat)
    for _ in range(600):
        if d.date() > end:
            break
        if d.date() >= start:
            out.append(d)
        if step:
            d += timedelta(days=step)
        else:
            months = 3 if meeting.repeat == "quarterly" else 1
            y, m = divmod(d.month - 1 + months, 12)
            # same weekday and week of the month ("first Tuesday"), the way planning meetings are usually set
            nth = (meeting.first.day - 1) // 7
            first = date(d.year + y, m + 1, 1)
            target = first + timedelta(days=(meeting.first.weekday() - first.weekday()) % 7 + 7 * nth)
            if target.month != first.month:
                target -= timedelta(days=7)
            d = timezone.make_aware(datetime.combine(target, timezone.localtime(meeting.first).time()))
    return out


@login_required
def calendar_view(request, site_id=None):
    """Copy Rocket's calendar: blog posts, pages, lead magnets, scripts and emails to write. Social posts live in Post Rocket."""
    month = calendars.month_of(request)
    site = client = None
    if site_id:
        site, client = _client(site_id)
        clients = [client]
        if month >= timezone.localdate().replace(day=1):
            slots.sync_client(client, [month])
    else:
        clients = [c for c in Client.objects.all() if "content" in (c.areas or [])]
    cal = calendars.build(request, clients, calendars.CONTENT_KINDS, month)
    progress = []
    if client:
        kinds = dict(Item.KINDS)
        for cid, (done, total, what) in slots.progress(client, month, kinds=calendars.CONTENT_KINDS).items():
            progress.append({"what": what, "done": done, "total": total, "pct": round(100 * done / total) if total else 0})
    return render(request, "content/calendar.html", {
        "site": site, "client": client, "all": not site_id, "progress": progress, "kind_class": KIND_CLASS,
        "new_url": reverse("content:new", args=[site.id]) if site else "", "app_label": "writing", **cal,
    })


@login_required
@require_POST
def move(request, item_id):
    it = get_object_or_404(Item, id=item_id)
    try:
        it.due = date.fromisoformat(request.POST.get("due", ""))
    except ValueError:
        return HttpResponse("bad date", status=400)
    it.updated_by = request.user.get_username()
    it.save(update_fields=["due", "updated_by", "updated_at"])
    return HttpResponse("ok")


@login_required
@require_POST
def new_item(request, site_id):
    site, client = _client(site_id)
    kind = request.POST.get("kind") if request.POST.get("kind") in calendars.CONTENT_KINDS else Item.BLOG
    try:
        due = date.fromisoformat(request.POST.get("due", ""))
    except ValueError:
        due = timezone.localdate()
    it = Item.objects.create(client=client, kind=kind, title=request.POST.get("title", "").strip()[:300], due=due,
                             assignee=request.user, updated_by=request.user.get_username())
    return redirect("content:item", item_id=it.id)


@login_required
def item(request, item_id):
    it = get_object_or_404(Item.objects.select_related("client", "assignee"), id=item_id)
    if it.kind in calendars.SOCIAL_KINDS:
        return redirect("social:post", item_id=it.id)  # social and Google posts are written in Post Rocket
    client = it.client
    site = client.main
    rich = editing.is_rich(it)
    if request.method == "POST":
        do = request.POST.get("do", "save")
        before = it.status
        user = request.user
        if editing.stale(it, request.POST.get("version"), user):
            # Someone else saved while this person was editing: keep both, overwrite nothing.
            editing.snapshot(it, "Your copy (someone else saved first)", user, title=request.POST.get("title", it.title),
                             body=html.sanitize(request.POST.get("body", "")) if rich else request.POST.get("body", ""))
            messages.error(request, f"{it.updated_by} saved this while you were editing. Their version is shown; yours is in History "
                                    "as “Your copy”, ready to restore or copy from.")
            return redirect("content:item", item_id=it.id)
        changed = editing.apply_fields(it, request.POST)
        it.brief = request.POST.get("brief", it.brief)
        if request.POST.get("template", it.template) in TEMPLATES or request.POST.get("template") == "":
            it.template = request.POST.get("template", it.template)
        if request.POST.get("kind") in dict(Item.KINDS):
            it.kind = request.POST["kind"]
        it.platform = request.POST.get("platform", it.platform)[:20]
        try:
            it.due = date.fromisoformat(request.POST.get("due", "")) if request.POST.get("due") else it.due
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
                    if it.body.strip():
                        editing.snapshot(it, "Before AI draft", user)
                    it.title = it.title or title
                    if rich:
                        it.body, it.body_format = html.sanitize(html.from_markdown(body)), "html"
                    else:
                        it.body = body
                    changed = True
                    if it.status == Item.IDEA:
                        it.status = Item.DRAFT
                    messages.success(request, "Drafted. Read it through, fill any [ADD: …] gaps, then mark it ready for review.")
                except Exception as exc:
                    messages.error(request, ai.explain_error(exc))
        elif do == "wordpress":
            if not site or not connector._plugin_at_least(site, WP_MIN):
                messages.error(request, f"Update the Query Rocket Connector plugin to {WP_MIN} or newer on {site.domain if site else 'the site'}.")
            elif not it.body.strip():
                messages.error(request, "Write it first.")
            else:
                try:
                    r = connector.call(site, "POST", "/draft", editing.wordpress_payload(it), timeout=45)
                    it.wp_post_id = r.get("post_id")
                    it.published_url = r.get("edit_url", "")[:1000]
                    messages.success(request, "Saved as a draft in WordPress" + (" with its SEO title, description and keyword" if it.meta_title or it.meta_description else "")
                                     + ". Review and publish it there.")
                except connector.ConnectorError as exc:
                    messages.error(request, str(exc))
        elif do == "pdf":
            if it.kind != Item.MAGNET or not it.body.strip():
                messages.error(request, "Only a written lead magnet can become a PDF.")
            else:
                it.pdf_token = it.pdf_token or secrets.token_urlsafe(18)
                messages.success(request, "The PDF link is ready. It shows the latest approved text.")
        it.updated_by = user.get_username()
        it.save()
        if changed:
            editing.snapshot(it, "AI draft" if do == "draft" else "Saved", user)
        if it.status != before or do in ("draft",):
            slots.tick_checklist(client, it.due.replace(day=1))
        return redirect("content:item", item_id=it.id)
    ctx = {
        "site": site, "client": client, "it": it, "templates": for_kind(it.kind), "kinds": [(k, l) for k, l in Item.KINDS if k in calendars.CONTENT_KINDS],
        "statuses": Item.STATUSES,
        "people": User.objects.filter(is_active=True).order_by("first_name", "username"),
        "pdf_url": request.build_absolute_uri(reverse("pub:magnet", args=[it.pdf_token])) if it.pdf_token else "",
        "can_wp": it.kind in (Item.BLOG, Item.PAGE), "version": editing.version(it),
    }
    if rich:
        ctx.update({"body_html": editing.body_html(it), "wp_ready": bool(site and getattr(site, "connector", None)) and connector._plugin_at_least(site, WP_MIN),
                    "images_ready": bool(site) and wp_images.ready(site), "ai_on": ai.ai_enabled(),
                    "revisions": it.revisions.all()[:40], "featured_json": json.dumps(it.featured or {})})
        return render(request, "content/editor.html", ctx)
    return render(request, "content/item.html", ctx)


@login_required
@require_POST
def autosave(request, item_id):
    it = get_object_or_404(Item, id=item_id)
    if editing.stale(it, request.POST.get("version"), request.user):
        return JsonResponse({"conflict": True, "by": it.updated_by, "at": timezone.localtime(it.updated_at).strftime("%-I:%M %p")}, status=409)
    if editing.apply_fields(it, request.POST) or any(f in request.POST for f in ("slug", "excerpt", "meta_title", "meta_description", "focus_keyword", "categories", "tags", "featured")):
        it.updated_by = request.user.get_username()
        it.save()
        editing.snapshot(it, "Autosave", request.user, merge_autosave=True)
    return JsonResponse({"ok": True, "version": editing.version(it), "saved_at": timezone.localtime(it.updated_at).strftime("%-I:%M %p")})


@login_required
def revisions(request, item_id):
    it = get_object_or_404(Item, id=item_id)
    rid = request.GET.get("id")
    if rid:
        r = get_object_or_404(Revision, id=rid, item=it)
        body = r.body if r.body_format == "html" else html.from_markdown(r.body)
        return JsonResponse({"id": r.id, "title": r.title, "body": body, "at": timezone.localtime(r.at).strftime("%b %-d, %-I:%M %p"), "by": r.by})
    return JsonResponse({"revisions": [{"id": r.id, "note": r.note, "by": r.by, "words": r.words,
                                        "at": timezone.localtime(r.at).strftime("%b %-d, %-I:%M %p")} for r in it.revisions.all()[:100]]})


@login_required
@require_POST
def rewrite(request, item_id):
    it = get_object_or_404(Item.objects.select_related("client"), id=item_id)
    action, text = request.POST.get("action", ""), request.POST.get("text", "")
    if action not in editing.REWRITE or not text.strip():
        return JsonResponse({"error": "Select some text first."}, status=400)
    if not ai.ai_enabled():
        return JsonResponse({"error": "Add the Anthropic key in Master setup first."}, status=400)
    try:
        return JsonResponse({"text": editing.rewrite(it, action, text)})
    except Exception as exc:
        return JsonResponse({"error": ai.explain_error(exc)}, status=502)


@login_required
def meetings(request, site_id):
    site, client = _client(site_id)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "add":
            try:
                first = timezone.make_aware(datetime.fromisoformat(request.POST.get("first", "")))
            except ValueError:
                messages.error(request, "Pick the date and time of the first meeting.")
                return redirect("content:meetings", site_id=site.id)
            mt = Meeting.objects.create(client=client, title=request.POST.get("title", "").strip()[:200] or "Content planning",
                                        first=first, repeat=request.POST.get("repeat") if request.POST.get("repeat") in dict(Meeting.REPEATS) else Meeting.MONTHLY,
                                        notes=request.POST.get("notes", "")[:2000])
            mt.attendees.set(User.objects.filter(id__in=request.POST.getlist("attendees"), is_active=True))
            messages.success(request, f"Added {mt.title}. It's on the calendar and in the weekly reminders.")
        elif do == "remove":
            Meeting.objects.filter(id=request.POST.get("meeting"), client=client).update(active=False)
        return redirect("content:meetings", site_id=site.id)
    today = timezone.localdate()
    rows = []
    for mt in Meeting.objects.filter(client=client, active=True).prefetch_related("attendees"):
        nxt = meeting_dates(mt, today, today + timedelta(days=120))
        rows.append({"m": mt, "next": nxt[0] if nxt else None})
    return render(request, "content/meetings.html", {"site": site, "client": client, "rows": rows, "repeats": Meeting.REPEATS,
                                                     "people": User.objects.filter(is_active=True).order_by("first_name", "username")})


def magnet(request, token):
    """Public: the lead magnet PDF, for the people who signed up for it. Only approved or published text is served."""
    it = Item.objects.select_related("client").filter(pdf_token=token, kind=Item.MAGNET).first()
    if not it or not it.is_done:
        raise Http404
    main = it.client.main
    data = pdf.build(it.title or "Guide", editing.body_markdown(it), it.client.name, main.domain if main else "")
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="{(it.title or "guide")[:60]}.pdf"'
    return resp



@login_required
def brief(request, item_id):
    """GET: the brief as JSON. POST: build (or rebuild) it for the focus keyword, from search or pasted links."""
    from django.http import JsonResponse
    from . import brief as brief_
    from .models import Brief
    it = get_object_or_404(Item.objects.select_related("client"), id=item_id)
    b = Brief.objects.filter(item=it).first()
    if request.method == "POST":
        kw = (request.POST.get("keyword") or it.focus_keyword or it.title or "").strip()[:120]
        urls = [u.strip() for u in (request.POST.get("urls") or "").split() if u.strip().startswith(("http://", "https://"))][:10]
        if not kw:
            return JsonResponse({"status": "failed", "error": "Add a focus keyword first."}, status=400)
        if not urls and not brief_.configured():
            return JsonResponse({"status": "failed", "error": "No search key is set up. Paste the top results' links instead.", "need_urls": True}, status=400)
        b, _ = Brief.objects.get_or_create(item=it, defaults={"keyword": kw})
        b.keyword, b.status, b.error, b.made_by = kw, Brief.QUEUED, "", (request.user.get_full_name() or request.user.username)[:150]
        b.location = (request.POST.get("location") or "").strip()[:120]
        b.save()
        brief_.build_task.delay(b.id, urls or None)
        b.refresh_from_db()
    if not b:
        return JsonResponse({"status": "none", "can_search": brief_.configured(), "keyword": it.focus_keyword})
    return JsonResponse({**brief_.as_json(b), "can_search": brief_.configured()})
