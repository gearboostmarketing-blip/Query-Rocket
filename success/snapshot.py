"""The client-facing 'where we are' page. Only things the client should see: work done, what the plan
promised and delivered, results, what's next, and their own requests. Never health scores, billing or notes."""
import hashlib
import secrets
from datetime import timedelta

from django.utils import timezone

from core import areas, checklists
from core.crypto import decrypt, encrypt
from core.models import ChecklistEntry

from . import health
from .models import Request, Snapshot


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def build(client, month=None, today=None):
    today = today or timezone.localdate()
    month = month or checklists.month_start(today)
    done = {}
    for e in ChecklistEntry.objects.filter(checklist__site__client=client, checklist__month=month).exclude(done_at=None).order_by("done_at"):
        label = areas.BY_KEY[e.area].label if e.area in areas.BY_KEY else "Other"
        if e.area == "success":
            continue
        done.setdefault(label, [])
        title = e.title.removeprefix("Client asked: ")
        if title not in done[label]:
            done[label].append(title)
    plan = []
    try:
        from content import slots
        plan = [{"what": w, "done": d, "total": t} for d, t, w in slots.progress(client, month).values()]
        from content.models import Item
        upcoming = [{"title": it.title or it.get_kind_display(), "kind": it.get_kind_display(), "due": it.due.isoformat()}
                    for it in Item.objects.filter(client=client, due__gte=today, due__lte=today + timedelta(days=21))
                    .exclude(status=Item.DONE)[:8]]
    except ImportError:
        upcoming = []
    res = [{"label": r["label"], "now": r["now"], "before": r["before"], "change": r["change"]}
           for r in health.results(client, today) if r["now"] or r["before"]]
    reqs = [{"title": r.title, "status": r.get_status_display(), "note": r.note}
            for r in Request.objects.filter(client=client).filter(created_at__gte=timezone.now() - timedelta(days=60))[:12]]
    prog = checklists.client_progress(client, month)
    return {"client": client.name, "agency": client.agency.name if client.agency else "", "month": month.isoformat(),
            "made": today.isoformat(), "progress": prog,
            "done": [{"area": k, "items": v[:12], "more": max(0, len(v) - 12)} for k, v in done.items()],
            "plan": plan, "results": res, "upcoming": upcoming, "requests": reqs}


def create(client, user, note="", month=None):
    token = secrets.token_urlsafe(24)
    snap = Snapshot.objects.create(
        client=client, month=month or checklists.month_start(), token_hash=_hash(token), token_enc=encrypt(token),
        note=note.strip()[:3000], data=build(client, month), created_by=user.get_username() if user else "",
        expires_at=timezone.now() + timedelta(days=Snapshot.DAYS))
    return snap, token


def token_of(snap):
    return decrypt(snap.token_enc)


def find(token):
    snap = Snapshot.objects.filter(token_hash=_hash(token or "")).select_related("client").first()
    return snap if snap and snap.live else None
