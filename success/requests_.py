"""Client requests: each one lands on the right area's checklist so it's done with the month's work."""
from django.utils import timezone

from core import checklists
from core.models import ChecklistEntry

from .models import Request


def route(req):
    """Put the request on its area's checklist for this month (main site). Idempotent."""
    if req.entry_id or not req.is_open:
        return req.entry
    site = req.client.main_site or req.client.sites.first()
    if not site:
        return None
    cl = checklists.for_month(site)
    req.entry = ChecklistEntry.objects.create(
        checklist=cl, title=f"Client asked: {req.title}"[:200], help=(req.detail or "")[:400], area=req.area,
        category="general", order=5, assignee=req.assignee)
    req.save(update_fields=["entry"])
    return req.entry


def set_status(req, status, note=""):
    req.status = status
    if note:
        req.note = note[:300]
    req.done_at = timezone.now() if status == Request.DONE else None
    req.save(update_fields=["status", "note", "done_at"])
    if req.entry_id:
        if status == Request.DONE:
            ChecklistEntry.objects.filter(id=req.entry_id, done_at=None).update(done_at=timezone.now())
        elif status == Request.DECLINED:
            # Not doing it: it shouldn't count against the month either way.
            ChecklistEntry.objects.filter(id=req.entry_id).delete()
            req.entry = None
            req.save(update_fields=["entry"])


def sync(client):
    """A request whose checklist task was ticked is done."""
    for req in Request.objects.filter(client=client, status__in=Request.OPEN, entry__done_at__isnull=False):
        req.status, req.done_at = Request.DONE, req.entry.done_at
        req.save(update_fields=["status", "done_at"])
