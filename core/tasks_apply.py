import logging
from datetime import timedelta

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from .connector import ConnectorError, apply, verify
from .models import Fix

log = logging.getLogger(__name__)
VERIFY_DELAYS = [60, 300, 900, 3600]  # caches (Breeze, Varnish, Cloudflare) can lag


@shared_task(acks_late=True, time_limit=60 * 30)
def sync_wordpress(site_id):
    """After connecting: read every page's SEO fields, then send fixes approved while the plugin was missing."""
    from .connector import send_waiting, sync_wp_pages
    from .models import Site
    site = Site.objects.get(id=site_id)
    try:
        n = sync_wp_pages(site)
    except ConnectorError as exc:
        site.connector.last_error = str(exc)
        site.connector.save(update_fields=["last_error"])
        return str(exc)
    return f"read {n} pages, sent {send_waiting(site)} waiting fixes"


@shared_task
def recheck_unverified():
    """Fixes that weren't visible in the first hour: keep looking for a week, so a slow cache never leaves a good fix marked wrong."""
    from datetime import timedelta

    from django.utils import timezone
    now, n = timezone.now(), 0
    for fix in Fix.objects.filter(status=Fix.APPLIED, applied_at__lt=now - timedelta(minutes=90),
                                  applied_at__gte=now - timedelta(days=7)).order_by("applied_at")[:200]:
        verify_fix.delay(fix.id, len(VERIFY_DELAYS) - 1)
        n += 1
    return n


@shared_task
def heal_connections():
    """A site that had one bad moment shouldn't stay marked disconnected until someone presses Test."""
    from .connector import test_connection
    from .models import SiteConnector
    back = 0
    stale = Q(last_ok_at__isnull=True) | Q(last_ok_at__lt=timezone.now() - timedelta(hours=20))  # once a day: version and update address
    for conn in SiteConnector.objects.exclude(secret_enc="").filter(~Q(last_error="") | stale).select_related("site"):
        if test_connection(conn.site):
            back += 1
    return back


@shared_task(acks_late=True)
def apply_fix(fix_id):
    fix = Fix.objects.select_related("site", "page").get(id=fix_id)
    if fix.status not in (Fix.APPROVED, Fix.APPLYING):
        return "skipped"
    try:
        apply(fix)
    except ConnectorError as exc:
        fix.status = Fix.FAILED
        fix.error = ("Not applied: the field was changed on the site since Query Rocket read it. Recrawl and try again."
                     if exc.status == 409 else f"Not applied: {exc}")
        fix.save(update_fields=["status", "error"])
        return fix.error
    except Exception as exc:  # unexpected reply from the plugin: fail loudly instead of sitting in "Applying"
        log.exception("Apply crashed for fix %s", fix_id)
        fix.status, fix.error = Fix.FAILED, f"Not applied: unexpected error ({type(exc).__name__}: {exc})"[:1000]
        fix.save(update_fields=["status", "error"])
        return fix.error
    from .outcomes import snapshot_baseline
    snapshot_baseline(fix)
    verify_fix.apply_async(args=[fix.id, 0], countdown=VERIFY_DELAYS[0])
    return "applied"


@shared_task(acks_late=True)
def verify_fix(fix_id, attempt):
    from django.utils import timezone
    fix = Fix.objects.select_related("site", "page").get(id=fix_id)
    if fix.status != Fix.APPLIED:
        return "skipped"
    try:
        ok = verify(fix)
    except Exception as exc:
        log.warning("Verify failed for fix %s: %s", fix_id, exc)
        ok = False
    if ok:
        fix.status, fix.verified_at, fix.error = Fix.VERIFIED, timezone.now(), ""
        fix.save(update_fields=["status", "verified_at", "error"])
        from .tasks import refresh_page
        refresh_page.delay(fix.page_id)
        return "verified"
    if attempt + 1 < len(VERIFY_DELAYS):
        verify_fix.apply_async(args=[fix.id, attempt + 1], countdown=VERIFY_DELAYS[attempt + 1])
        return "retrying"
    fix.error = ("Saved in WordPress, but the live page doesn't show it yet. Usually that's a cache, and this clears by itself: "
                 "Query Rocket looks again every hour for a week. If it stays, a page builder or theme is overriding it.")
    fix.save(update_fields=["error"])
    return "unverified"
