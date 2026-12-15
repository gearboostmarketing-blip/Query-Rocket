"""Each morning, the person looking after clients gets one short email if anything needs them. Nothing if not."""
from celery import shared_task
from django.contrib.auth.models import User
from django.core.mail import EmailMessage

from core import areas, conf
from core.models import Client

from . import health


def digest():
    """{user: [lines]} of what needs each person today."""
    owners = list(User.objects.filter(is_active=True, is_superuser=True))
    out = {}
    for c in Client.objects.exclude(main_site=None).select_related("care__manager"):
        h = health.for_client(c)
        lines = []
        if h.checkin_due:
            lines.append("check-in due" + (f" (last contact {h.days_since} days ago)" if h.days_since is not None else " (none logged yet)"))
        if h.overdue_requests:
            lines.append(f"{h.overdue_requests} overdue request{'s' if h.overdue_requests != 1 else ''}")
        if h.band == health.RISK:
            lines.append(f"at risk: {h.reasons[0][1] if h.reasons else ''}")
        if not lines:
            continue
        people = [h.manager] if h.manager and h.manager.is_active and "success" in areas.user_keys(h.manager) else owners
        for u in people:
            out.setdefault(u, []).append(f"{c.name}: " + "; ".join(lines))
    return out


@shared_task
def morning_digest():
    if "success" not in areas.live_keys() or not conf.email_configured():
        return 0
    sent = 0
    for user, lines in digest().items():
        if not user.email:
            continue
        body = "Clients that need you today:\n\n" + "\n".join(f"- {l}" for l in lines) + \
            "\n\nOpen Client success in Query Rocket for the details.\n"
        EmailMessage(f"{len(lines)} client{'s' if len(lines) != 1 else ''} need you today", body,
                     conf.get("DEFAULT_FROM_EMAIL"), [user.email], connection=conf.mail_connection()).send()
        sent += 1
    return sent
