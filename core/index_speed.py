"""Google's view of each page: is it indexed (Search Console URL Inspection), and how fast is it on a phone (PageSpeed Insights).

Results live on the Page rows; checks.py turns them into issues like everything else, so nothing new needs its own screen.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import conf, google

log = logging.getLogger(__name__)

INDEX_FRESH_DAYS = 7
SPEED_FRESH_DAYS = 25
KEY_TYPES = ("home", "service", "location", "service_location", "product_category")


def _indexable(site):
    return site.pages.filter(status_code__gte=200, status_code__lt=300, redirect_to="", blocked_by_robots=False) \
        .exclude(meta_robots__icontains="noindex")


def index_candidates(site, force=False):
    """Pages Google ought to have, never-checked first, then the longest since a check."""
    qs = _indexable(site).exclude(page_type__in=("legal", "utility"))
    if not force:
        fresh = timezone.now() - timedelta(days=INDEX_FRESH_DAYS)
        qs = qs.exclude(index_checked_at__gte=fresh)
    return list(qs.order_by("index_checked_at", "-in_sitemap", "-inbound_link_count")[:settings.INDEX_CHECKS_PER_RUN])


def check_index(site, force=False):
    link = getattr(site, "google", None)
    if not link or not link.account or not link.gsc_property:
        return {"checked": 0, "skipped": "Search Console isn't linked for this site."}
    checked, error = 0, ""
    for page in index_candidates(site, force):
        try:
            r = google.inspect_url(link.account, link.gsc_property, page.url)
        except google.QuotaError as exc:
            error = str(exc)
            break
        except google.GoogleError as exc:
            error = str(exc)
            if checked == 0:
                break  # the first call failing means every call will: don't burn through the quota
            continue
        page.index_verdict = r["verdict"][:12]
        page.index_coverage = r["coverage"][:200]
        page.index_fetch = r["fetch"][:40]
        page.google_canonical = (r["google_canonical"] or "")[:1000]
        page.google_last_crawl = parse_datetime(r["last_crawl"]) if r["last_crawl"] else None
        page.index_checked_at = timezone.now()
        page.save(update_fields=["index_verdict", "index_coverage", "index_fetch", "google_canonical",
                                 "google_last_crawl", "index_checked_at"])
        checked += 1
    return {"checked": checked, "error": error}


def speed_candidates(site, force=False):
    """Homepage, then the pages with the most search clicks, then key service and location pages."""
    pages = _indexable(site)
    if not force:
        pages = pages.exclude(psi_checked_at__gte=timezone.now() - timedelta(days=SPEED_FRESH_DAYS))
    pages = list(pages)
    from .models import PageDaily
    since = timezone.now().date() - timedelta(days=28)
    clicks = dict(PageDaily.objects.filter(site=site, date__gte=since).values("url").annotate(c=Sum("clicks"))
                  .values_list("url", "c"))

    def rank(p):
        return (p.path != "/", -(clicks.get(p.url) or 0), p.page_type not in KEY_TYPES, -p.inbound_link_count)
    return sorted(pages, key=rank)[:settings.SPEED_PAGES_PER_SITE]


def speed_state(site):
    """What the speed test is doing now: {"total", "done", "running", "error"}."""
    return cache.get(f"qr-speed-run:{site.id}") or {}


def _speed_state(site, **kw):
    cache.set(f"qr-speed-run:{site.id}", kw, 60 * 60)


def check_speed(site, force=False, page_ids=None):
    """Test pages on a phone. page_ids: just these, whenever they were last tested."""
    key = conf.get("PAGESPEED_API_KEY") or ""
    pages = list(_indexable(site).filter(id__in=page_ids)) if page_ids else speed_candidates(site, force)
    checked, error, total = 0, "", len(pages)
    for n, page in enumerate(pages):
        _speed_state(site, running=True, done=n, total=total, now=page.path)
        problem = ""
        for attempt in range(2):  # Google's own test server fails now and then; one more go usually works
            try:
                r = google.pagespeed(page.url, key)
                problem = ""
                break
            except google.QuotaError as exc:
                problem = str(exc)
                error = problem
                break
            except google.GoogleError as exc:
                problem = str(exc)
            except Exception as exc:  # timeouts on very slow pages
                problem = f"PageSpeed Insights didn't finish for {page.url} ({type(exc).__name__})."
        page.psi_tried_at = timezone.now()
        if problem:
            page.psi_error = problem[:400]
            page.save(update_fields=["psi_error", "psi_tried_at"])
            if error:
                break  # over the limit: every other page would be refused too
            continue
        page.psi_score, page.psi_field = r["score"], r["field"]
        page.psi_lcp_ms, page.psi_inp_ms, page.psi_cls = r["lcp_ms"], r["inp_ms"], r["cls"]
        page.psi_opportunities, page.psi_checked_at, page.psi_error = r["opportunities"], timezone.now(), ""
        page.save(update_fields=["psi_score", "psi_field", "psi_lcp_ms", "psi_inp_ms", "psi_cls",
                                 "psi_opportunities", "psi_checked_at", "psi_error", "psi_tried_at"])
        checked += 1
    failed = total - checked
    if not error and failed:
        error = f"{failed} page{'s' if failed != 1 else ''} couldn't be tested. The reason is next to each one on the Speed tab."
    _speed_state(site, running=False, done=checked, total=total, error=error)
    return {"checked": checked, "error": error}


def summary(site):
    """One calm line each for the site overview."""
    pages = _indexable(site).exclude(page_type__in=("legal", "utility"))
    inspected = pages.exclude(index_checked_at=None)
    total = inspected.count()
    indexed = inspected.filter(index_verdict="PASS").count()
    last_index = inspected.order_by("-index_checked_at").values_list("index_checked_at", flat=True).first()
    speed = list(site.pages.exclude(psi_checked_at=None).order_by("url"))
    speed.sort(key=lambda p: (p.path != "/", p.psi_score if p.psi_score is not None else 101))
    link = getattr(site, "google", None)
    return {
        "gsc_linked": bool(link and link.account and link.gsc_property),
        "inspected": total, "indexed": indexed, "not_indexed": total - indexed,
        "never_checked": pages.filter(index_checked_at=None).count(),
        "last_index": last_index,
        "speed": speed[:6],
        "slow": sum(1 for p in speed if p.psi_field == "SLOW" or (p.psi_score is not None and p.psi_score < 50)),
        "last_speed": max((p.psi_checked_at for p in speed), default=None),
    }
