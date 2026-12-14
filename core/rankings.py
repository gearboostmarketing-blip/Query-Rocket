"""Ranking flags from Search Console data, so the monthly review starts from a short list instead of a spreadsheet.

- Drops: pages whose average position got 5+ worse, last 28 days against the 28 before.
- Striking distance: searches where the site sits at positions 8 to 15 with real impressions.
- CTR outliers: searches on page one that get far fewer clicks than that position usually earns.
"""
from collections import defaultdict
from datetime import timedelta

from django.db.models import Max

from .models import PageDaily, QueryStat

# Rough share of clicks by position on page one (organic, desktop and mobile blended).
EXPECTED_CTR = {1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05, 6: 0.04, 7: 0.03, 8: 0.025, 9: 0.02, 10: 0.018}


def _window(site, days=28):
    last = PageDaily.objects.filter(site=site).aggregate(m=Max("date"))["m"]
    if not last:
        return None
    return last - timedelta(days=days - 1), last


def _positions(site, start, end):
    """{url: (weighted average position, impressions, clicks)} for a date range."""
    acc = defaultdict(lambda: [0.0, 0, 0])
    for url, pos, imp, clk in PageDaily.objects.filter(site=site, date__gte=start, date__lte=end).values_list(
            "url", "position", "impressions", "clicks"):
        if imp:
            acc[url][0] += pos * imp
            acc[url][1] += imp
            acc[url][2] += clk
    return {u: (a[0] / a[1], a[1], a[2]) for u, a in acc.items() if a[1]}


def drops(site, min_drop=5, min_impressions=20, limit=10):
    w = _window(site)
    if not w:
        return []
    start, end = w
    now = _positions(site, start, end)
    before = _positions(site, start - timedelta(days=28), start - timedelta(days=1))
    out = []
    for url, (pos, imp, clk) in now.items():
        if url in before and imp >= min_impressions:
            was = before[url][0]
            if pos - was >= min_drop:
                out.append({"url": url, "was": round(was, 1), "now": round(pos, 1), "change": round(pos - was, 1),
                            "impressions": imp, "clicks": clk})
    return sorted(out, key=lambda r: -r["change"])[:limit]


def striking(site, low=8, high=15, min_impressions=20, limit=15):
    rows = QueryStat.objects.filter(site=site, position__gte=low, position__lte=high, impressions__gte=min_impressions) \
        .order_by("-impressions")[:limit]
    return [{"query": r.query, "url": r.url, "position": round(r.position, 1), "impressions": r.impressions,
             "clicks": r.clicks} for r in rows]


def ctr_outliers(site, min_impressions=100, ratio=0.5, limit=10):
    out = []
    for r in QueryStat.objects.filter(site=site, position__lte=10.5, impressions__gte=min_impressions):
        expected = EXPECTED_CTR.get(max(1, round(r.position)), 0.018)
        ctr = r.clicks / r.impressions
        if ctr < expected * ratio:
            out.append({"query": r.query, "url": r.url, "position": round(r.position, 1), "impressions": r.impressions,
                        "clicks": r.clicks, "ctr": round(ctr * 100, 1), "expected": round(expected * 100, 1)})
    return sorted(out, key=lambda r: -r["impressions"])[:limit]


def flags(site):
    has_data = PageDaily.objects.filter(site=site).exists() or QueryStat.objects.filter(site=site).exists()
    return {"has_data": has_data, "drops": drops(site), "striking": striking(site), "ctr": ctr_outliers(site)}
