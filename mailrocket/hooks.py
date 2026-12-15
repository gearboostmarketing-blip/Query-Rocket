"""Who joins the list and which automations start, from what Data and the CRM see. Plus email numbers for the hub."""
import re
from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.dispatch import receiver
from django.utils import timezone

from data import metrics
from data.models import Event
from data.signals import person_activity

SIGNUP_FORM = re.compile(r"newsletter|signup|sign-up|subscribe|magnet|download|guide|checklist|optin|opt-in", re.I)


def enroll(person, trigger, value=""):
    from .models import Automation, Enrollment
    for auto in Automation.objects.filter(client=person.client, trigger=trigger, active=True).prefetch_related("steps"):
        if auto.trigger_value and value and auto.trigger_value.lower() not in value.lower():
            continue
        steps = list(auto.steps.all())
        if not steps:
            continue
        Enrollment.objects.get_or_create(automation=auto, person=person, defaults={
            "next_step": 0, "next_at": timezone.now() + timedelta(days=steps[0].wait_days)})


@receiver(person_activity)
def on_activity(sender, person, event, message="", **kwargs):
    if "email" not in (person.client.areas or []) or not person.email_hash:
        return
    from . import sending
    form = str((event.props or {}).get("form", ""))
    opted_in = (event.props or {}).get("optin") in ("1", 1, True, "true")
    if event.kind == Event.FORM and (opted_in or SIGNUP_FORM.search(form)):
        _, made = sending.subscribe(person, f"form {form}".strip(), at=event.ts)
        if made:
            enroll(person, "signup", form)
    elif event.kind == Event.ORDER:
        if opted_in:
            sending.subscribe(person, "checkout", tags=["customer"], at=event.ts)
        enroll(person, "order")


def lead_won(person):
    if "email" in (person.client.areas or []):
        enroll(person, "won")


def process_due(base_url, now=None):
    """Send every automation step that's due. Called every few minutes."""
    from . import sending
    from .models import Enrollment, Subscription
    now = now or timezone.now()
    n = 0
    for en in Enrollment.objects.filter(finished_at=None, next_at__lte=now, automation__active=True).select_related("automation", "person", "automation__domain"):
        steps = list(en.automation.steps.select_related("design"))
        if en.next_step >= len(steps):
            en.finished_at = now
            en.save(update_fields=["finished_at"])
            continue
        sub = Subscription.objects.filter(client=en.automation.client, person=en.person).first()
        if not sub or sub.status != Subscription.SUBSCRIBED:
            en.finished_at = now  # they left the list: stop quietly
            en.save(update_fields=["finished_at"])
            continue
        ok, _ = sending.health(en.automation.client)
        if not ok:
            continue  # paused: try again later
        step = steps[en.next_step]
        if sending.send_one(sub, step.design, en.automation.domain, base_url, step=step):
            n += 1
        en.next_step += 1
        if en.next_step >= len(steps):
            en.finished_at = now
        else:
            en.next_at = now + timedelta(days=steps[en.next_step].wait_days)
        en.save(update_fields=["next_step", "next_at", "finished_at"])
    return n


@metrics.collector
def email(client, day):
    from .models import Send, Subscription
    start = timezone.make_aware(datetime.combine(day, time.min))
    end = start + timedelta(days=1)
    s = Send.objects.filter(client=client, sent_at__gte=start, sent_at__lt=end).aggregate(
        sent=Count("id"), opened=Count("id", filter=~Q(opened_at=None)), clicked=Count("id", filter=~Q(clicked_at=None)),
        bounced=Count("id", filter=Q(bounced=True)))
    unsubs = Subscription.objects.filter(client=client, status="unsubscribed", changed_at__gte=start, changed_at__lt=end).count()
    new = Subscription.objects.filter(client=client, consented_at__gte=start, consented_at__lt=end).count()
    if not (s["sent"] or unsubs or new):
        return []
    return [("email", "sent", "", s["sent"]), ("email", "opened", "", s["opened"]), ("email", "clicked", "", s["clicked"]),
            ("email", "bounced", "", s["bounced"]), ("email", "unsubscribed", "", unsubs), ("email", "subscribers_new", "", new)]
email.source = "email"
metrics.LABELS.update({("email", "sent"): "Emails sent", ("email", "opened"): "Emails opened", ("email", "clicked"): "Email clicks",
                       ("email", "unsubscribed"): "Unsubscribes", ("email", "subscribers_new"): "New subscribers"})
