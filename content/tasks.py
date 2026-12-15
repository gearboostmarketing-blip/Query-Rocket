"""Monday reminders: each person's content due this week (and anything late), plus their client meetings."""
from datetime import timedelta

from celery import shared_task
from django.contrib.auth.models import User
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone

from core import conf


@shared_task
def weekly_reminders():
    from .models import Item, Meeting
    from .views import meeting_dates
    from core.models import Client
    from . import slots
    today = timezone.localdate()
    end = today + timedelta(days=6)
    for c in Client.objects.all():
        if "content" in (c.areas or []):
            slots.sync_client(c)
    sent = 0
    for u in User.objects.filter(is_active=True).exclude(email=""):
        items = list(Item.objects.filter(assignee=u, due__lte=end).exclude(status__in=(Item.APPROVED, Item.DONE)).select_related("client").order_by("due"))
        meets = []
        for mt in Meeting.objects.filter(active=True, attendees=u).select_related("client"):
            meets += [(d, mt) for d in meeting_dates(mt, today, end)]
        if not items and not meets:
            continue
        lines = [f"Good morning{(' ' + u.first_name) if u.first_name else ''}. Here's your week in Query Rocket.", ""]
        late = [i for i in items if i.due < today]
        if late:
            lines += ["Late:"] + [f"  • {i.client.name}: {i} (was due {i.due:%a %b %-d})" for i in late] + [""]
        week = [i for i in items if i.due >= today]
        if week:
            lines += ["Due this week:"] + [f"  • {i.due:%a}: {i.client.name}: {i}" for i in week] + [""]
        if meets:
            lines += ["Meetings:"] + [f"  • {timezone.localtime(d):%a %b %-d, %-I:%M %p}: {mt.client.name}: {mt.title}" for d, mt in sorted(meets, key=lambda x: x[0])]
        msg = EmailMultiAlternatives(f"Your week: {len(items)} to write, {len(meets)} meeting{'s' if len(meets) != 1 else ''}",
                                     "\n".join(lines), conf.get("DEFAULT_FROM_EMAIL"), [u.email], connection=conf.mail_connection())
        try:
            msg.send()
            sent += 1
        except Exception:
            continue
    return sent
