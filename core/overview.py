"""What the SEO screens say about one site: what to do next, clicks by week, which pages moved, and the audit by kind of problem."""
from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Max, Q, Sum
from django.urls import reverse

from . import coverage, metrics
from .models import Fix, Issue, PageDaily, TrackedKeyword

WEEKS = 16


def keyword_counts(site):
    d = TrackedKeyword.objects.filter(site=site).aggregate(total=Count("id"), top10=Count("id", filter=Q(position__lte=10)), was=Count("id", filter=Q(previous__lte=10)))
    return {**d, "d": d["top10"] - d["was"]} if d["total"] else None


def next_steps(site, groups, staff):
    """[(what, why, button, link)], at most five, the ones that matter most first."""
    out, sid = [], [site.id]
    c = getattr(site, "connector", None)
    if c and c.secret_enc and c.last_error:
        out.append(("Get the WordPress connection back", c.last_error[:180], "See how to fix", reverse("site_connect", args=sid) if staff else ""))
    waiting = site.fixes.filter(status=Fix.PROPOSED).count()
    if waiting:
        out.append((f"Approve {waiting} {'fix' if waiting == 1 else 'fixes'}", "Written and checked. They go live when you say yes.", "Review", reverse("site_fixes", args=sid)))
    for g in [g for g in groups if g["severity"] == Issue.CRITICAL][:2]:
        out.append((g["label"], f"{g['n']} {'page' if g['n'] == 1 else 'pages'}. Critical: this keeps pages from showing up or working.", "See pages", reverse("site_issues", args=sid) + f"?code={g['code']}"))
    if (site.profile or {}).get("business_name") and not site.profile_confirmed:
        out.append(("Confirm the business profile", "Some fixes wait for this, because they put its phone and address on the site.", "Check it", reverse("profile_edit", args=sid)))
    fell = [k for k in TrackedKeyword.objects.filter(site=site, previous__lte=10) if k.dropped_out or (k.position and k.position > 10)]
    if fell:
        out.append((f"“{fell[0].keyword}” left the first page", f"{len(fell)} {'keyword' if len(fell) == 1 else 'keywords'} dropped out of the top 10.", "See keywords", reverse("site_keywords", args=sid)))
    for w in metrics.closest_wins(site, limit=1) if getattr(site, "google", None) else []:
        page = site.pages.filter(url=w.url).first()
        if page:
            out.append((f"Push “{w.query}” up", f"Number {w.position:.0f} on Google and seen {w.impressions:,} times in 28 days. {page.path} is close.", "Open page", reverse("page_detail", args=[page.id])))
    for g in [g for g in groups if g["severity"] == Issue.WARNING][:2]:
        out.append((g["label"], f"{g['n']} {'page' if g['n'] == 1 else 'pages'}.", "See pages", reverse("site_issues", args=sid) + f"?code={g['code']}"))
    return out[:5]


def weekly_clicks(site):
    """Bars for an inline SVG: clicks from Google in full weeks, ending on the last day Google has reported."""
    last = PageDaily.objects.filter(site=site).aggregate(d=Max("date"))["d"]
    if not last:
        return None
    start = last - timedelta(days=7 * WEEKS - 1)
    by_day = dict(PageDaily.objects.filter(site=site, date__gte=start).order_by().values("date").annotate(n=Sum("clicks")).values_list("date", "n"))
    weeks = [(start + timedelta(days=7 * w), sum(by_day.get(start + timedelta(days=7 * w + d), 0) for d in range(7))) for w in range(WEEKS)]
    while len(weeks) > 1 and weeks[0][1] == 0:
        weeks.pop(0)
    top = max(n for _, n in weeks)
    if not top or len(weeks) < 3:
        return None
    step, base, tall = 720 / len(weeks), 170, 140
    bars = []
    for i, (day, n) in enumerate(weeks):
        h, w = max(round(n / top * tall, 1), 1 if n else 0), min(step - 6, 40)
        x, r = round(i * step + (step - w) / 2, 1), min(4, h)
        bars.append({"d": f"M{x},{base}v{-(h - r)}q0,{-r} {r},{-r}h{w - 2 * r:.1f}q{r},0 {r},{r}v{h - r}z", "n": n, "day": day, "end": day + timedelta(days=6),
                     "mid": round(i * step + step / 2, 1), "top": base - h - 7, "hit": round(i * step, 1), "label": n == top or i == len(weeks) - 1})
    return {"bars": bars, "step": round(step, 1), "first": bars[0], "last": bars[-1], "top": top}


def moved_pages(site, limit=6):
    """Pages whose clicks changed most: 28 days against the 28 before."""
    (start, end), (p_start, p_end) = metrics.window(), metrics.window(offset=28)
    now, was = Q(date__gte=start, date__lte=end), Q(date__gte=p_start, date__lte=p_end)
    rows = PageDaily.objects.filter(site=site, date__gte=p_start, date__lte=end).order_by().values("url").annotate(now=Sum("clicks", filter=now, default=0), was=Sum("clicks", filter=was, default=0))
    big = sorted((r for r in rows if abs(r["now"] - r["was"]) >= 5), key=lambda r: -abs(r["now"] - r["was"]))[:limit]
    pages = {p.url: p for p in site.pages.filter(url__in=[r["url"] for r in big])}
    return [{**r, "d": r["now"] - r["was"], "abs": abs(r["now"] - r["was"]), "page": pages.get(r["url"])} for r in big]


def _action(site, code, states):
    """The one button for a kind of problem: {"label", "href"}, or {"label", "write": True} to have fixes written."""
    fixes, sid = reverse("site_fixes", args=[site.id]), [site.id]
    if states[coverage.WAITING]:
        n = states[coverage.WAITING]
        return coverage.WAITING, {"label": f"Approve {n} {'fix' if n == 1 else 'fixes'}", "href": fixes}
    for s in (coverage.NEXT, coverage.HELD):
        if states[s]:
            return s, {"label": "Write fixes", "write": True}
    for s in (coverage.DRAFT_FAILED, coverage.YOU_SAID_NO):
        if states[s]:
            return s, {"label": "See pages and drafts", "href": f"?code={code}"}
    for s in (coverage.SETUP, coverage.PERSON):
        if states[s]:
            return s, {"label": "See the steps", "href": f"{fixes}?tab=byhand#todo-{code}"}
    return (coverage.LIVE if states[coverage.LIVE] else coverage.LEFT), None


def audit(site):
    """One row per kind of problem: how many pages, how many Query Rocket is fixing, how many need a person, and what to do."""
    from .rules import rule
    from .views import _group_label
    by_code = defaultdict(list)
    for i in coverage.explain(site):
        by_code[i.code].append(i)
    rows = []
    for code, items in by_code.items():
        states = defaultdict(int)
        for i in items:
            states[i.state] += 1
        state, action = _action(site, code, states)
        todo = next(i for i in items if i.state == state).state_note
        rows.append({"code": code, "label": _group_label(code, items[0].title), "severity": items[0].severity, "n": len(items), "why": rule(items[0].rule)["summary"],
                     "states": [(coverage.LABELS[s], states[s]) for s in coverage.ORDER if states[s]], "todo": todo, "action": action,
                     "ours": sum(states[s] for s in coverage.BY_US), "theirs": sum(states[s] for s in coverage.BY_PERSON)})
    return sorted(rows, key=lambda r: (Issue.SEVERITY_ORDER[r["severity"]], -r["n"]))


def listing_gaps(site):
    from . import localmap
    return [c for c in localmap.local_strength(site)["checks"] if not c["ok"]]
