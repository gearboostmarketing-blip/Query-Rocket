"""Each Rocket's home: all its clients in one dashboard (same shape as Query Rocket's site list)."""
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from . import apphome, checklists
from .apphome import Row


def _month():
    return checklists.month_start()


@login_required
def content_home(request):
    from content import calendars, slots
    from content.models import Item
    month, today = _month(), timezone.localdate()
    rows, late_total, review_total = [], 0, 0
    for c in apphome.clients_for("content"):
        items = Item.objects.filter(client=c, kind__in=calendars.CONTENT_KINDS, due__gte=month, due__lte=today.replace(day=28) + timedelta(days=4))
        due = [i for i in items if i.due.month == month.month]
        done = sum(i.is_done for i in due)
        late = sum(1 for i in due if i.due < today and not i.is_done)
        review = sum(1 for i in due if i.status == Item.REVIEW)
        late_total += late
        review_total += review
        nxt = Item.objects.filter(client=c, kind__in=calendars.CONTENT_KINDS, due__gte=today).exclude(status=Item.DONE).order_by("due").first()
        chips = ([(f"{late} late", "bad")] if late else []) + ([(f"{review} to review", "accent")] if review else []) + ([("On track", "good")] if due and not late else [])
        rows.append(Row(c, reverse("content:calendar", args=[c.main_site_id]), [f"{done} / {len(due)}" if due else "—", nxt.due.strftime("%b %-d") if nxt else "—"], chips,
                        sub=(f"Next: {nxt.title or nxt.get_kind_display()}" if nxt else c.main_site.domain)))
    return apphome.page(request, title="Copy Rocket", sub="Every client's writing this month: blog posts, pages, lead magnets, scripts and email copy.",
                        stats=[{"label": "Clients", "value": len(rows)}, {"label": "Late pieces", "value": late_total, "tone": "bad" if late_total else ""},
                               {"label": "Waiting for review", "value": review_total, "tone": "accent" if review_total else ""}],
                        columns=["This month", "Next due"], rows=rows, actions=[("Calendar", reverse("content:calendar_all"))])


@login_required
def social_home(request):
    from content import calendars
    from content.models import Item
    from social.models import Account, Publication
    month, today = _month(), timezone.localdate()
    rows = []
    failed_total = Publication.objects.filter(status=Publication.FAILED).count()
    for c in apphome.clients_for("social"):
        accts = list(Account.objects.filter(client=c).values_list("platform", flat=True))
        due = list(Item.objects.filter(client=c, kind__in=calendars.SOCIAL_KINDS, due__gte=month, due__lte=today.replace(day=28) + timedelta(days=4)))
        due = [i for i in due if i.due.month == month.month]
        posted = Publication.objects.filter(account__client=c, status=Publication.PUBLISHED, published_at__date__gte=month).count()
        queued = Publication.objects.filter(account__client=c, status=Publication.QUEUED).count()
        failed = Publication.objects.filter(account__client=c, status=Publication.FAILED).count()
        late = sum(1 for i in due if i.due < today and not i.is_done)
        chips = ([(f"{failed} failed", "bad")] if failed else []) + ([(f"{late} late", "bad")] if late else []) + \
                ([(f"{queued} scheduled", "accent")] if queued else []) + ([("No accounts", "warn")] if not accts else [])
        rows.append(Row(c, reverse("social:calendar", args=[c.main_site_id]), [f"{sum(i.is_done for i in due)} / {len(due)}" if due else "—", posted, len(set(accts))],
                        chips, sub=", ".join(sorted({p.title() if p != "gbp" else "Google" for p in accts})) or "No accounts connected"))
    return apphome.page(request, title="Post Rocket", sub="Every client's social and Google posts: planned, scheduled and published.",
                        stats=[{"label": "Clients", "value": len(rows)}, {"label": "Failed posts", "value": failed_total, "tone": "bad" if failed_total else "", "href": reverse("social:queue_all") + "?show=failed"}],
                        columns=["Planned", "Published", "Accounts"], rows=rows, actions=[("Post queue", reverse("social:queue_all")), ("Calendar", reverse("social:calendar_all"))])


@login_required
def email_home(request):
    from mailrocket import sending
    from mailrocket.models import Automation, Campaign, Send, SendingDomain, Subscription
    rows, subs_total = [], 0
    for c in apphome.clients_for("email"):
        subs = Subscription.objects.filter(client=c, status=Subscription.SUBSCRIBED).count()
        subs_total += subs
        last = Campaign.objects.filter(client=c).exclude(sent_at=None).order_by("-sent_at").first()
        rate = "—"
        if last:
            agg = last.sends.aggregate(n=Count("id", filter=~Q(sent_at=None)), k=Count("id", filter=~Q(clicked_at=None)))
            rate = f"{round(100 * agg['k'] / agg['n'])}%" if agg["n"] else "—"
        ok, why = sending.health(c)
        verified = SendingDomain.objects.filter(client=c, status="verified").exists()
        autos = Automation.objects.filter(client=c, active=True).count()
        drafts = Campaign.objects.filter(client=c, status__in=("draft", "scheduled")).count()
        chips = ([("Paused", "bad")] if "Paused" in why else []) + ([("No sending domain", "warn")] if not verified else []) + \
                ([(f"{autos} automation{'s' if autos != 1 else ''} on", "good")] if autos else []) + ([(f"{drafts} draft{'s' if drafts != 1 else ''}", "")] if drafts else [])
        rows.append(Row(c, reverse("email:home", args=[c.main_site_id]), [subs, last.sent_at.strftime("%b %-d") if last else "—", rate], chips,
                        sub=f"Last: {last.name}" if last else "No campaigns sent yet"))
    return apphome.page(request, title="Mail Rocket", sub="Every client's list, campaigns and automations.",
                        stats=[{"label": "Clients", "value": len(rows)}, {"label": "Subscribers", "value": f"{subs_total:,}"}],
                        columns=["Subscribers", "Last sent", "Clicked"], rows=rows)


@login_required
def local_home(request):
    from localrocket.models import GbpLink, Review
    rows, unanswered_total = [], 0
    month = _month()
    for c in apphome.clients_for("local"):
        link = GbpLink.objects.filter(client=c).first()
        revs = Review.objects.filter(client=c)
        stars = [r.rating for r in revs if r.rating]
        unanswered = revs.filter(reply="").count()
        unanswered_total += unanswered
        new = revs.filter(created_at__date__gte=month).count()
        chips = ([(f"{unanswered} to answer", "bad" if unanswered > 2 else "accent")] if unanswered else []) + ([("Profile not linked", "warn")] if not link else [])
        rows.append(Row(c, reverse("local:reviews", args=[c.main_site_id]), [f"{sum(stars) / len(stars):.1f}★" if stars else "—", len(stars), new], chips,
                        sub=(link.title if link and link.title else c.main_site.domain)))
    return apphome.page(request, title="Local", sub="Every client's Google profile, reviews and map pack.",
                        stats=[{"label": "Clients", "value": len(rows)}, {"label": "Reviews to answer", "value": unanswered_total, "tone": "accent" if unanswered_total else ""}],
                        columns=["Rating", "Reviews", "New this month"], rows=rows)


@login_required
def crm_home(request):
    from crm.models import Call, Lead
    month = _month()
    rows, waiting_total = [], 0
    week = timezone.now() - timedelta(days=7)
    for c in apphome.clients_for("crm"):
        leads = Lead.objects.filter(client=c)
        waiting = leads.filter(stage=Lead.NEW, first_response_at=None).count()
        waiting_total += waiting
        open_n = leads.filter(stage__in=Lead.OPEN).count()
        won = leads.filter(stage=Lead.WON, closed_at__date__gte=month)
        value = sum(l.value_cents for l in won)
        missed = Call.objects.filter(client=c, started_at__gte=week, status__in=("missed", "busy", "failed")).count()
        chips = ([(f"{waiting} waiting for a reply", "bad")] if waiting else []) + ([(f"{missed} missed calls this week", "warn")] if missed else [])
        rows.append(Row(c, reverse("crm:today", args=[c.main_site_id]), [leads.filter(created_at__date__gte=month).count(), open_n, f"${value / 100:,.0f}"], chips))
    return apphome.page(request, title="Leads by client", sub="Every client's leads, follow-ups and calls.",
                        stats=[{"label": "Clients", "value": len(rows)}, {"label": "Leads waiting for a reply", "value": waiting_total, "tone": "bad" if waiting_total else "", "href": reverse("crm:today_all")}],
                        columns=["New this month", "Open", "Won this month"], rows=rows, actions=[("Today", reverse("crm:today_all"))])


@login_required
def data_home(request):
    from data import metrics
    from data.models import Collector
    today = timezone.localdate()
    start, end = today - timedelta(days=30), today - timedelta(days=1)
    rows = []
    for c in apphome.clients_for("data"):
        visitors = metrics.total(c, "web", "visitors", start, end)
        leads = metrics.total(c, "crm", "leads", start, end)
        actions = metrics.total(c, "web", "actions", start, end)
        on = Collector.objects.filter(site__client=c, enabled=True).exists()
        chips = [("Collecting", "good")] if on else [("Collection off", "warn")]
        rows.append(Row(c, reverse("data:dashboard", args=[c.main_site_id]),
                        [f"{int(visitors):,}" if visitors is not None else "—", f"{int(actions):,}" if actions is not None else "—", f"{int(leads):,}" if leads is not None else "—"], chips))
    return apphome.page(request, title="Data and reports", sub="Every client's numbers from every source, last 30 days.",
                        stats=[{"label": "Clients", "value": len(rows)}], columns=["Visitors", "Calls, forms, orders", "Leads"], rows=rows)
