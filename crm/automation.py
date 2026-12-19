"""Automatic follow-ups (Lead Rocket → Automations).

A workflow starts when something happens (a new lead, a form, a chat, a missed call, a booking, a stage change, an
email or text from the customer) and runs its steps: wait, text, email, make a task, move the stage, tell the team.

Guard rails, all on by default:
- A workflow does nothing until someone with settings access turns it on (who and when is recorded).
- It stops when the person replies, when the lead is won or lost, or when they opt out (STOP / the email link).
- Texts wait for 8am–8pm in the client's time zone, and the first automatic text to someone says how to opt out.
- Each step is claimed before it runs, so two workers never send the same message twice.
- Review requests are never automatic (Local Rocket → Review requests); there is no review step here on purpose.
"""
import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import hours as hours_
from . import leads, notify
from .models import Activity, Lead, Task, Workflow, WorkflowRun

log = logging.getLogger(__name__)

STEP_TYPES = [("wait", "Wait"), ("text", "Send a text"), ("email", "Send an email"), ("task", "Make a task"),
              ("stage", "Move the lead"), ("notify", "Tell the team")]
UNITS = {"minutes": 1, "hours": 60, "days": 1440}
MAX_STEPS = 20
TAGS = ["{first_name}", "{business}", "{booking_link}", "{appointment_time}", "{service}", "{phone}"]

TEMPLATES = {
    "instant_reply": ("Instant reply to new leads", "new_lead", "", [
        {"type": "text", "body": "Hi {first_name}, thanks for reaching out to {business}! We got your message and will get back to you shortly."},
        {"type": "email", "subject": "We got your message", "body": "Hi {first_name},\n\nThanks for reaching out to {business}. We got your message and someone will get back to you shortly.\n\nIf it's urgent, call us at {phone}."},
    ]),
    "no_answer": ("Haven't reached them yet", "new_lead", "", [
        {"type": "wait", "amount": 1, "unit": "days"},
        {"type": "text", "body": "Hi {first_name}, it's {business} following up. When's a good time to talk?"},
        {"type": "wait", "amount": 2, "unit": "days"},
        {"type": "email", "subject": "Still looking for help?", "body": "Hi {first_name},\n\nWe tried to reach you about your request. Just reply to this email or book a time here: {booking_link}"},
        {"type": "wait", "amount": 3, "unit": "days"},
        {"type": "task", "title": "Last try: call {first_name}", "due_hours": 4},
    ]),
    "quote_follow_up": ("Quote follow-up", "stage", "quoted", [
        {"type": "wait", "amount": 3, "unit": "days"},
        {"type": "text", "body": "Hi {first_name}, just checking in on the quote from {business}. Any questions we can answer?"},
        {"type": "wait", "amount": 4, "unit": "days"},
        {"type": "email", "subject": "Your quote from {business}", "body": "Hi {first_name},\n\nWanted to make sure you saw our quote. Happy to walk through it or adjust anything. Just reply here."},
        {"type": "wait", "amount": 7, "unit": "days"},
        {"type": "task", "title": "Call {first_name} about the quote", "due_hours": 24},
    ]),
    "missed_call": ("Missed call text-back", "missed_call", "", [
        {"type": "text", "body": "Sorry we missed your call! This is {business}. How can we help? Reply here and we'll get right back to you."},
    ]),
    "email_auto_reply": ("Email auto-reply", "emailed", "", [
        {"type": "email", "subject": "We got your email", "body": "Hi {first_name},\n\nThanks for your email. We'll get back to you within one business day.\n\n{business}"},
    ]),
    "booked": ("After someone books", "booked", "", [
        {"type": "notify", "body": "{first_name} booked {service} for {appointment_time}."},
    ]),
}


def clean_steps(raw):
    out = []
    for s in (raw or [])[:MAX_STEPS]:
        if not isinstance(s, dict) or s.get("type") not in dict(STEP_TYPES):
            continue
        t = s["type"]
        if t == "wait":
            unit = s.get("unit") if s.get("unit") in UNITS else "days"
            try:
                amount = max(1, min(365 * 24 * 60, int(s.get("amount") or 1)))
            except (TypeError, ValueError):
                amount = 1
            out.append({"type": t, "amount": amount, "unit": unit})
        elif t == "text":
            body = str(s.get("body") or "").strip()[:600]
            if body:
                out.append({"type": t, "body": body})
        elif t == "email":
            body = str(s.get("body") or "").strip()[:5000]
            if body:
                out.append({"type": t, "subject": str(s.get("subject") or "").strip()[:150] or "Following up", "body": body})
        elif t == "task":
            try:
                due = max(0, min(24 * 30, int(s.get("due_hours") or 0)))
            except (TypeError, ValueError):
                due = 0
            out.append({"type": t, "title": str(s.get("title") or "Follow up").strip()[:200], "due_hours": due})
        elif t == "stage":
            to = s.get("to") if s.get("to") in dict(Lead.STAGES) else Lead.CONTACTED
            out.append({"type": t, "to": to})
        elif t == "notify":
            body = str(s.get("body") or "").strip()[:600]
            if body:
                out.append({"type": t, "body": body})
    return out


def from_template(client, key):
    name, trigger, value, steps = TEMPLATES[key]
    return Workflow.objects.create(client=client, name=name, trigger=trigger, trigger_value=value, steps=clean_steps(steps),
                                   once_per_person_days=1 if trigger == "emailed" else 0,
                                   stop_on_reply=trigger not in ("booked",))


def describe(step):
    t = step["type"]
    if t == "wait":
        n, u = step["amount"], step["unit"]
        return f"Wait {n} {u[:-1] if n == 1 else u}"
    if t == "text":
        return f"Text: “{step['body'][:80]}”"
    if t == "email":
        return f"Email: {step['subject']}"
    if t == "task":
        return f"Task: {step['title']}"
    if t == "stage":
        return f"Move to {dict(Lead.STAGES)[step['to']]}"
    return f"Tell the team: {step['body'][:80]}"


# ------------------------------------------------------------------ starting and stopping

def fire(trigger, lead=None, person=None, value="", appointment=None):
    """Something happened. Start every workflow that's on and listening for it. Returns the runs started."""
    person = person or (lead.person if lead else None)
    if person is None:
        return []
    client = person.client
    if "crm" not in (client.areas or []):
        return []
    started = []
    now = timezone.now()
    for wf in Workflow.objects.filter(client=client, trigger=trigger, on=True):
        if wf.trigger_value and str(wf.trigger_value).lower() != str(value or "").lower():
            continue
        if not wf.steps:
            continue
        runs = WorkflowRun.objects.filter(workflow=wf, person=person)
        if runs.filter(status=WorkflowRun.ACTIVE).filter(Q(lead=lead) if lead else Q()).exists():
            continue  # already running for them
        if wf.once_per_person_days and runs.filter(started_at__gte=now - timedelta(days=wf.once_per_person_days)).exists():
            continue
        run = WorkflowRun.objects.create(workflow=wf, lead=lead, person=person, next_at=now, started_at=now,
                                         appointment=appointment, history=[[now.isoformat(), "Started"]])
        started.append(run)
        transaction.on_commit(lambda rid=run.id: run_now.delay(rid))
    return started


def stop(person, reason, *, replies_only=False, lead=None, keep=None):
    """Stop someone's active follow-ups. `replies_only` stops just the ones set to stop on a reply."""
    qs = WorkflowRun.objects.filter(person=person, status=WorkflowRun.ACTIVE)
    if lead is not None:
        qs = qs.filter(Q(lead=lead) | Q(lead=None))
    if replies_only:
        qs = qs.filter(workflow__stop_on_reply=True)
    if keep:
        qs = qs.exclude(id__in=[r.id for r in keep])
    now = timezone.now().isoformat()
    n = 0
    for run in qs:
        run.status, run.stopped_reason = WorkflowRun.STOPPED, reason[:120]
        run.history = (run.history or []) + [[now, f"Stopped: {reason}"]]
        run.save(update_fields=["status", "stopped_reason", "history"])
        n += 1
    return n


def they_replied(person, how):
    """A reply by text, email or chat: the conversation is live, so automatic chasing stops."""
    return stop(person, f"They replied by {how}", replies_only=True)


# ------------------------------------------------------------------ running

def _fill(text, run):
    person, client = run.person, run.person.client
    first = (person.name or "").split(" ")[0] or "there"
    appt = run.appointment
    when = ""
    if appt:
        from .booking import local_label
        when = local_label(appt)
    phone = ""
    try:
        from .models import PhoneSettings, TrackingNumber
        ps = PhoneSettings.objects.filter(client=client).first()
        tn = TrackingNumber.objects.filter(client=client, active=True, source="direct").first()
        phone = (ps.business_number if ps and ps.business_number else "") or (tn.number if tn else "")
    except Exception:
        pass
    from .public import widget_of
    link = f"{notify.base_url()}/w/{widget_of(client).key}/book/"
    return (text.replace("{first_name}", first).replace("{business}", client.name).replace("{booking_link}", link)
            .replace("{appointment_time}", when).replace("{service}", appt.service.name if appt and appt.service else "your appointment")
            .replace("{phone}", phone or "us"))


def _note(run, what):
    run.history = ((run.history or []) + [[timezone.now().isoformat(), what[:300]]])[-60:]


def _closed(run):
    lead = run.lead
    if not lead:
        return False
    lead.refresh_from_db(fields=["stage"])
    # A stage workflow for "won" (a thank-you, say) keeps running; everything else stops when the lead closes.
    return lead.stage in (Lead.WON, Lead.LOST) and not (run.workflow.trigger == "stage" and run.workflow.trigger_value == lead.stage)


def _do(run, step):
    """Carry out one step. Returns a line for the history. Never raises for an expected reason."""
    wf, person, lead, t = run.workflow, run.person, run.lead, step["type"]
    if t == "text":
        from django.conf import settings
        if not getattr(settings, "TWILIO_SMS_MARKETING_ENABLED", True):
            return "Marketing SMS is disabled"
        first_text = not Activity.objects.filter(person=person, kind=Activity.TEXT, body__startswith="Auto-text").exists()
        try:
            sent = notify.text(person, _fill(step["body"], run), add_stop=first_text)
        except notify.NotSent as exc:
            return f"Text skipped: {exc}"
        leads.log(person, Activity.TEXT, f"Auto-text ({wf.name}): {sent}", lead=lead)
        return "Texted"
    if t == "email":
        try:
            notify.email(person, _fill(step["subject"], run), _fill(step["body"], run), marketing=True, signer=person.client.name)
        except notify.NotSent as exc:
            return f"Email skipped: {exc}"
        leads.log(person, Activity.EMAIL, f"Auto-email ({wf.name}): {_fill(step['subject'], run)}", lead=lead)
        return "Emailed"
    if t == "task":
        Task.objects.create(client=person.client, person=person, lead=lead, title=_fill(step["title"], run),
                            due_at=timezone.now() + timedelta(hours=step.get("due_hours", 0)))
        return "Made a task"
    if t == "stage":
        if lead and leads.set_stage(lead, step["to"]):
            return f"Moved to {dict(Lead.STAGES)[step['to']]}"
        return "Stage unchanged"
    if t == "notify":
        from . import alerts
        emails, _ = alerts.recipients(person.client)
        if emails:
            from django.core.mail import EmailMessage
            from core import conf
            body = _fill(step["body"], run)
            if lead:
                body += f"\n\n{notify.base_url()}/crm/leads/{lead.id}/"
            try:
                EmailMessage(f"{person.client.name}: {body.splitlines()[0][:80]}", body, conf.get("DEFAULT_FROM_EMAIL"), emails,
                             connection=conf.mail_connection()).send()
            except Exception as exc:  # mail down: note it, move on
                return f"Team email failed: {exc.__class__.__name__}"
            return "Told the team"
        return "Nobody to tell (Lead Rocket → Setup → Alerts)"
    return "Unknown step"


def advance(run, now=None):
    """Run a workflow from where it is until it has to wait. Safe to call from several workers at once."""
    now = now or timezone.now()
    wf = run.workflow
    for _ in range(MAX_STEPS + 1):
        run.refresh_from_db()
        if run.status != WorkflowRun.ACTIVE or run.next_at > now:
            return run
        if not wf.on:
            return run  # paused: picks up where it was when switched back on
        if _closed(run):
            run.status, run.stopped_reason = WorkflowRun.STOPPED, "Lead closed"
            _note(run, "Stopped: lead won or lost")
            run.save(update_fields=["status", "stopped_reason", "history"])
            return run
        steps = wf.steps or []
        if run.step >= len(steps):
            run.status = WorkflowRun.DONE
            _note(run, "Finished")
            run.save(update_fields=["status", "history"])
            return run
        step = steps[run.step]
        if step["type"] == "text" and wf.quiet_hours:
            from .booking import tz_of
            tzname = tz_of(run.person.client)
            if hours_.quiet(now, tzname):
                later = hours_.next_morning(now, tzname)
                WorkflowRun.objects.filter(id=run.id, step=run.step).update(next_at=later)
                return run
        # Claim the step: only one worker gets past this line for a given step.
        claimed = WorkflowRun.objects.filter(id=run.id, step=run.step, status=WorkflowRun.ACTIVE).update(
            step=run.step + 1, next_at=now + timedelta(minutes=UNITS[step["unit"]] * step["amount"]) if step["type"] == "wait" else now)
        if not claimed:
            return run
        if step["type"] == "wait":
            run.refresh_from_db()
            _note(run, describe(step))
            run.save(update_fields=["history"])
            continue
        try:
            what = _do(run, step)
        except Exception as exc:  # an outage shouldn't wedge the run; the step counts as attempted
            log.exception("workflow %s step %s", wf.id, run.step)
            what = f"Failed: {exc.__class__.__name__}"
        run.refresh_from_db()
        _note(run, what)
        run.save(update_fields=["history"])
    return run


@shared_task
def run_now(run_id):
    run = WorkflowRun.objects.select_related("workflow", "person", "lead").filter(id=run_id).first()
    if run:
        advance(run)


@shared_task
def process_due():
    """Every minute: move every run that's due."""
    n = 0
    for run in WorkflowRun.objects.filter(status=WorkflowRun.ACTIVE, next_at__lte=timezone.now(), workflow__on=True).select_related(
            "workflow", "person", "lead")[:500]:
        advance(run)
        n += 1
    return n
