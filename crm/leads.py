"""Lead logic shared by the hooks, the call webhooks and the pages."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from data import sources
from data.models import Event

from .models import Activity, Lead

STALE_QUOTE_DAYS = 3


def open_lead(person):
    return Lead.objects.filter(person=person, stage__in=Lead.OPEN).order_by("-created_at").first()


def ensure_lead(person, came_by, at=None, summary="", source="", medium="", value_cents=0, stage=Lead.NEW):
    """The person's open lead, or a new one. A person never gets two open leads at once."""
    at = at or timezone.now()
    with transaction.atomic():
        lead = open_lead(person)
        if lead:
            if summary and not lead.summary:
                lead.summary = summary[:2000]
                lead.save(update_fields=["summary"])
            return lead, False
        lead = Lead.objects.create(
            client=person.client, person=person, stage=stage, value_cents=value_cents, came_by=came_by,
            source=source or person.first_source, medium=medium or person.first_medium,
            summary=summary[:2000], created_at=at, title=_title(person, summary),
            closed_at=at if stage in (Lead.WON, Lead.LOST) else None)
    if stage == Lead.NEW:
        from . import alerts, automation
        transaction.on_commit(lambda: alerts.queue(lead))
        transaction.on_commit(lambda: automation.fire("new_lead", lead, value=came_by))
    return lead, True


def _title(person, summary):
    name = person.name or (person.email.split("@")[0] if person.email_hash else "") or "New lead"
    first = " ".join((summary or "").split())[:60]
    return f"{name}: {first}" if first else name


def log(person, kind, body="", lead=None, by=None, at=None):
    at = at or timezone.now()
    a = Activity.objects.create(client=person.client, person=person, lead=lead, kind=kind, body=body[:4000], by=by, at=at)
    if lead and kind in Activity.RESPONSES and by is not None:
        responded(lead, at)
    return a


def responded(lead, at=None):
    if not lead.first_response_at:
        lead.first_response_at = at or timezone.now()
        lead.save(update_fields=["first_response_at"])


def set_stage(lead, stage, by=None, value_cents=None, lost_reason=""):
    if stage not in dict(Lead.STAGES) or stage == lead.stage:
        return False
    old = lead.get_stage_display()
    lead.stage = stage
    fields = ["stage"]
    if value_cents is not None:
        lead.value_cents, fields = value_cents, fields + ["value_cents"]
    if stage == Lead.LOST:
        lead.lost_reason = lost_reason if lost_reason in dict(Lead.LOST_REASONS) else "other"
        fields.append("lost_reason")
    lead.closed_at = timezone.now() if stage in (Lead.WON, Lead.LOST) else None
    fields.append("closed_at")
    lead.save(update_fields=fields)
    if stage != Lead.NEW and by is not None:
        responded(lead)
    if stage == Lead.WON:
        try:
            from mailrocket.hooks import lead_won
            lead_won(lead.person)
        except ImportError:
            pass
    log(lead.person, Activity.STAGE, f"{old} → {lead.get_stage_display()}", lead=lead, by=by)
    from . import automation
    started = automation.fire("stage", lead, value=stage)
    if stage in (Lead.WON, Lead.LOST):
        automation.stop(lead.person, f"Lead {lead.get_stage_display().lower()}", lead=lead, keep=started)
    return True


def briefing(lead):
    """A few plain lines a person can read in five seconds before calling back."""
    p = lead.person
    views = Event.objects.filter(person=p, kind=Event.PAGEVIEW)
    n = views.count()
    top = [r["path"] for r in views.values("path").order_by().distinct()[:3]]
    src = sources.MEDIUM_LABELS.get(lead.medium, lead.medium or "unknown")
    if lead.source and lead.source not in ("direct",) and lead.medium not in ("direct", ""):
        src += f" ({lead.source})"
    lines = []
    if lead.summary:
        lines.append(f"Asked: “{lead.summary[:240]}”")
    lines.append(f"Found the business through {src}.")
    if n:
        lines.append(f"Looked at {n} page{'s' if n != 1 else ''}" + (f", including {', '.join(top)}" if top else "") + ".")
    calls = lead.calls.count()
    missed = lead.calls.filter(status__in=("missed", "busy", "failed")).count()
    if calls:
        lines.append(f"Called {calls} time{'s' if calls != 1 else ''}" + (f", {missed} missed" if missed else "") + ".")
    if p.do_not_sell:
        lines.append("Asked not to have their data shared.")
    return lines


def next_action(lead, now=None):
    """What to do about this lead now, or "" if nothing is due."""
    now = now or timezone.now()
    if lead.stage == Lead.NEW and not lead.first_response_at:
        if lead.calls.filter(status__in=("missed", "busy", "failed")).exists():
            return "Call back: they called and nobody answered"
        return "Reply: new lead waiting"
    if lead.next_step_at and lead.next_step_at <= now:
        return lead.next_step or "Follow up"
    if lead.stage == Lead.QUOTED:
        last = lead.activity.order_by("-at").first()
        if (last.at if last else lead.created_at) < now - timedelta(days=STALE_QUOTE_DAYS):
            return f"Follow up on the quote (quiet {STALE_QUOTE_DAYS}+ days)"
    return ""


def wait_minutes(lead, now=None):
    now = now or timezone.now()
    end = lead.first_response_at or now
    return max(0, int((end - lead.created_at).total_seconds() // 60))
