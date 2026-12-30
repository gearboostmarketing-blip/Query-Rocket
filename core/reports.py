"""Monthly client reports: built from Query Rocket's own data, summarised in plain English, checked by a person, emailed.

The numbers are frozen into MonthlyReport.data when built, so a sent report never changes underneath the client.
"""
import logging
from datetime import date, timedelta

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Sum
from django.template.loader import render_to_string
from django.utils import timezone

from . import ai, conf
from .models import (AIScan, AnalyticsDaily, ChecklistEntry, Fix, Issue, MapScan, MonthlyReport, PageDaily, QueryStat)

log = logging.getLogger(__name__)

PLAIN_KIND = {
    Fix.TITLE: "Rewrote the search title", Fix.META: "Rewrote the search description", Fix.ALT: "Described an image",
    Fix.FOCUS: "Set the focus search phrase", Fix.SCHEMA: "Added business details for Google", Fix.LINK: "Fixed a broken link",
    Fix.NOINDEX: "Kept a page out of Google", Fix.INTERNAL_LINK: "Added a link from a related page",
    Fix.REDIRECTED_LINK: "Pointed a link straight at its page", Fix.REDIRECT: "Redirected a missing page",
    Fix.CANONICAL: "Fixed which address Google treats as the main one",
    Fix.INDEX: "Let Google show a page again", Fix.HEADING: "Gave a page one clear main heading", Fix.HTTPS: "Made a page load everything securely",
    Fix.SCHEMA_CLEAN: "Repaired the details Google reads", Fix.SITEMAP_OUT: "Tidied the list of pages Google gets",
    Fix.LLMS: "Added a summary for AI assistants", Fix.AI_BOTS: "Let AI assistants read the site",
}


def month_bounds(month):
    nxt = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    return month, nxt - timedelta(days=1)


def previous_month(d=None):
    d = d or timezone.localdate()
    return (d.replace(day=1) - timedelta(days=1)).replace(day=1)


def _search(sites, start, end):
    agg = PageDaily.objects.filter(site__in=sites, date__gte=start, date__lte=end).aggregate(c=Sum("clicks"), i=Sum("impressions"))
    rows = PageDaily.objects.filter(site__in=sites, date__gte=start, date__lte=end, impressions__gt=0).values_list("position", "impressions")
    imp = sum(i for _, i in rows)
    pos = round(sum(p * i for p, i in rows) / imp, 1) if imp else None
    ga = AnalyticsDaily.objects.filter(site__in=sites, date__gte=start, date__lte=end).aggregate(s=Sum("sessions"), k=Sum("key_events"))
    return {"clicks": agg["c"] or 0, "impressions": agg["i"] or 0, "position": pos,
            "sessions": ga["s"] or 0, "key_events": round(ga["k"] or 0)}


def _change(now, before, lower_is_better=False):
    if now is None or before in (None, 0):
        return None
    pct = round(100 * (now - before) / before)
    good = pct < 0 if lower_is_better else pct > 0
    return {"pct": pct, "good": good if pct else None}


def build(site, month):
    """Gather last month's story for a client: the site and, for a client with several sites, all of them together.
    Returns the data dict (also used to draft the summary)."""
    sites = site.client_sites
    multi = len(sites) > 1
    start, end = month_bounds(month)
    pstart, pend = month_bounds((start - timedelta(days=1)).replace(day=1))
    now, before = _search(sites, start, end), _search(sites, pstart, pend)
    search = {k: {"now": now[k], "before": before[k]} for k in now}
    for k in ("clicks", "impressions", "sessions", "key_events"):
        search[k]["change"] = _change(now[k], before[k])
    pos_change = None
    if now["position"] and before["position"]:
        diff = round(before["position"] - now["position"], 1)  # positive = moved up
        pos_change = {"diff": diff, "good": diff > 0 if diff else None}
    search["position"]["change"] = pos_change

    top_pages = list(PageDaily.objects.filter(site__in=sites, date__gte=start, date__lte=end).values("url")
                     .annotate(c=Sum("clicks")).filter(c__gt=0).order_by("-c")[:5])
    top_searches = list(QueryStat.objects.filter(site__in=sites, clicks__gt=0).order_by("-clicks")
                        .values("query", "clicks", "position")[:5])

    tz = timezone.get_current_timezone()
    a = timezone.make_aware(timezone.datetime(start.year, start.month, start.day), tz)
    b = timezone.make_aware(timezone.datetime(end.year, end.month, end.day, 23, 59, 59), tz)
    fixes = Fix.objects.filter(site__in=sites, status__in=[Fix.APPLIED, Fix.VERIFIED], applied_at__gte=a, applied_at__lte=b) \
        .select_related("page", "site").order_by("applied_at")
    where = lambda f: ((f.site.domain if multi else "") + (f.page.path if f.page else "")) if (f.page or multi) else ""
    fix_lines = [{"what": PLAIN_KIND.get(f.kind, f.get_kind_display()), "page": where(f)} for f in fixes[:12]]
    fix_counts = {}
    for f in fixes:
        fix_counts[PLAIN_KIND.get(f.kind, f.get_kind_display())] = fix_counts.get(PLAIN_KIND.get(f.kind, f.get_kind_display()), 0) + 1

    work = list(ChecklistEntry.objects.filter(checklist__site__in=sites, checklist__month=start).exclude(done_at=None)
                .order_by("order").values_list("title", flat=True))
    work = list(dict.fromkeys(work))  # the same task done on two sites reads as one line
    total_tasks = ChecklistEntry.objects.filter(checklist__site__in=sites, checklist__month=start).count()

    from .models import Page
    pages = Page.objects.filter(site__in=sites, status_code=200)
    inspected = pages.exclude(index_checked_at=None)
    home = pages.filter(url=site.url).first()
    health = {"critical": Issue.objects.filter(site__in=sites, severity=Issue.CRITICAL).count(),
              "warning": Issue.objects.filter(site__in=sites, severity=Issue.WARNING).count(),
              "indexed": inspected.filter(index_verdict="PASS").count(), "inspected": inspected.count(),
              "speed": home.psi_score if home else None}

    local = None
    if site.seo_tier == "authority":
        scans = MapScan.objects.filter(keyword__site=site, status="done", finished_at__gte=a, finished_at__lte=b) \
            .select_related("keyword").order_by("keyword_id", "-finished_at")
        seen, rows = set(), []
        for sc in scans:
            if sc.keyword_id in seen:
                continue
            seen.add(sc.keyword_id)
            rows.append({"keyword": sc.keyword.keyword, "top3": round(sc.top3_pct or 0), "avg": round(sc.avg_rank or 0, 1)})
        local = rows[:5]
        aiscan = AIScan.objects.filter(site=site, status="done", finished_at__gte=a, finished_at__lte=b).first()
        ai_vis = None
        if aiscan:
            answers = aiscan.answers.exclude(error__gt="")
            n = answers.count()
            ai_vis = {"mentioned": answers.filter(mentioned=True).count(), "total": n}
    else:
        ai_vis = None

    return {
        "month": start.isoformat(), "tier": site.seo_tier,
        "business": (site.profile or {}).get("business_name") or (site.client.name if multi else site.name),
        "domain": " + ".join(s.domain for s in sites), "sites": [s.domain for s in sites], "search": search,
        "top_pages": [{"path": _page_label(p["url"], sites, multi), "clicks": p["c"]} for p in top_pages],
        "top_searches": [{"query": q["query"], "clicks": q["clicks"], "position": round(q["position"], 1)} for q in top_searches],
        "fixes": fix_lines, "fix_counts": fix_counts, "fix_total": fixes.count(),
        "work": work, "tasks_done": len(work), "tasks_total": total_tasks,
        "health": health, "local": local, "ai": ai_vis,
    }


def _page_label(url, sites, multi):
    """A page as the report shows it: its path, with the site's address in front when a client has several sites."""
    from urllib.parse import urlparse
    u = urlparse(url)
    path = u.path or "/"
    return (u.netloc.lower().removeprefix("www.") + path) if multi else path


def draft_summary(site, data):
    """Two or three plain-English sentences a shop owner reads in a minute. Falls back to a plain template with AI off."""
    s = data["search"]
    fallback = (f"In {date.fromisoformat(data['month']):%B}, your site got {s['clicks']['now']} clicks from Google search"
                + (f" ({s['clicks']['change']['pct']:+d}% vs the month before)" if s['clicks']['change'] else "") + ". "
                + (f"We made {data['fix_total']} improvements to the site" if data["fix_total"] else "We kept the site healthy")
                + (f" and completed {data['tasks_done']} checklist tasks." if data["tasks_done"] else "."))
    if not ai.ai_enabled():
        return fallback
    try:
        prompt = ("Write 2 or 3 short sentences for a small business owner summarising their website's month in Google. "
                  "Plain words, no jargon (no 'SEO', 'CTR', 'SERP', 'impressions'; say 'times you showed up in Google'). "
                  "Lead with the result that matters most, mention what we did, stay honest about drops, never promise results. "
                  "No greeting, no sign-off.\n\nData:\n" + str({k: data[k] for k in ("month", "business", "search", "fix_counts", "tasks_done", "health")}))
        tool = {"name": "write_summary", "description": "Save the report summary.",
                "input_schema": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}}
        out = ai._call_tool(conf.get("AI_MODEL_PROFILE"), "You write monthly website reports for GearBoost Marketing's clients.",
                            prompt, tool, max_tokens=400)
        text = (out.get("summary") or "").strip()
        return text or fallback
    except Exception as exc:  # out of credit, network: the template still reads fine
        log.warning("Report summary for %s fell back: %s", site, exc)
        return fallback


def draft_next_steps(site, data):
    from . import rankings
    steps = []
    if data["health"]["critical"]:
        steps.append(f"Fix the {data['health']['critical']} urgent issue{'s' if data['health']['critical'] != 1 else ''} left on the site.")
    strike = rankings.striking(site, limit=3)
    if strike and site.seo_tier != "essentials":
        steps.append("Push searches close to page one: " + ", ".join(f"“{r['query']}”" for r in strike) + ".")
    waiting = Fix.objects.filter(site__in=site.client_sites, status=Fix.PROPOSED).count()
    if waiting:
        steps.append(f"Review and apply {waiting} more improvement{'s' if waiting != 1 else ''} we've prepared.")
    if not steps:
        steps.append("Keep the site healthy and watch for new opportunities.")
    return "\n".join(steps[:4])


def build_report(site, month=None, rebuild=False):
    """The client's report lives on its main site and covers all its sites."""
    site = site.client_main
    month = month or previous_month()
    rep, made = MonthlyReport.objects.get_or_create(site=site, month=month)
    if rep.status == MonthlyReport.SENT and not rebuild:
        return rep
    rep.data = build(site, month)
    rep.built_at = timezone.now()
    if made or not rep.summary.strip():
        rep.summary = draft_summary(site, rep.data)
    if made or not rep.next_steps.strip():
        rep.next_steps = draft_next_steps(site, rep.data)
    rep.save()
    return rep


def recipients(site):
    return [e.strip() for e in (site.report_emails or "").replace(";", ",").split(",") if "@" in e]


def render_email(rep):
    ctx = {"r": rep, "d": rep.data, "month": date.fromisoformat(rep.data["month"]) if rep.data.get("month") else rep.month,
           "next_steps": [s for s in rep.next_steps.splitlines() if s.strip()], "brand": "GearBoost Marketing",
           "reply_to": conf.get("REPORT_EMAIL_TO")[0] if conf.get("REPORT_EMAIL_TO") else ""}
    return render_to_string("core/email_client_report.html", ctx), render_to_string("core/email_client_report.txt", ctx)


def send(rep, user):
    to = recipients(rep.site)
    if not to:
        raise ValueError("Add the client's email on this page first.")
    html, text = render_email(rep)
    month = rep.month.strftime("%B %Y")
    reply = conf.get("REPORT_EMAIL_TO") or []
    msg = EmailMultiAlternatives(f"Your {month} website report", text, conf.get("DEFAULT_FROM_EMAIL"), to,
                                 reply_to=reply[:1] or None, bcc=reply[:1] or None, connection=conf.mail_connection())
    msg.attach_alternative(html, "text/html")
    msg.send()
    rep.status, rep.sent_at, rep.sent_to, rep.error = MonthlyReport.SENT, timezone.now(), ", ".join(to)[:500], ""
    if not rep.approved_at:
        rep.approved_by, rep.approved_at = user, timezone.now()
    rep.save()
    return to
