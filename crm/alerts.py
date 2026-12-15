"""The moment a lead arrives, the right people hear about it: by email and (where texting is registered) by text.
Each lead alerts once. Alerts run in the background so a website form never waits on them."""
from celery import shared_task
from django.core.mail import EmailMessage
from django.urls import reverse
from django.utils import timezone

from core import conf

from .models import AlertSettings, Lead


def recipients(client):
    s = AlertSettings.objects.filter(client=client).first()
    emails = list(s.emails) if s else []
    texts = list(s.texts) if s else []
    portal = []
    if not s or s.portal_users:
        from core.models import ClientAccess
        portal = [a.user.email for a in ClientAccess.objects.filter(client=client, user__is_active=True).select_related("user") if a.user.email]
    return sorted(set(e.lower() for e in emails + portal if e)), texts


def message(lead, base):
    p = lead.person
    who = p.name or p.phone or p.email or "Someone"
    how = {"form": "filled in a form", "call": "called", "text": "texted", "order": "ordered online", "manual": "was added"}.get(lead.came_by, "reached out")
    lines = [f"New lead for {lead.client.name}: {who} {how}."]
    if lead.summary:
        lines.append(f"“{lead.summary[:300]}”")
    if p.phone:
        lines.append(f"Phone: {p.phone}")
    if p.email:
        lines.append(f"Email: {p.email}")
    if lead.source:
        lines.append(f"Found you through: {lead.source}")
    lines.append(f"Open it: {base}{reverse('portal:lead', args=[lead.id])} (business login) · {base}{reverse('crm:lead', args=[lead.id])} (team)")
    lines.append("The first business to answer usually gets the job.")
    return "\n".join(lines)


@shared_task
def send_lead_alert(lead_id, base=""):
    lead = Lead.objects.select_related("person", "client").filter(id=lead_id).first()
    if not lead or lead.alerted_at:
        return 0
    if not Lead.objects.filter(id=lead.id, alerted_at=None).update(alerted_at=timezone.now()):
        return 0  # another worker already did
    from django.conf import settings
    base = base or (f"https://{settings.DOMAIN}" if settings.DOMAIN else "")
    emails, texts = recipients(lead.client)
    body = message(lead, base)
    n = 0
    if emails and conf.email_configured():
        who = lead.person.name or "New lead"
        EmailMessage(f"New lead: {who} ({lead.client.name})", body, conf.get("DEFAULT_FROM_EMAIL"), emails,
                     connection=conf.mail_connection()).send()
        n += len(emails)
    if texts:
        from . import messaging, twilio
        ok, tn = messaging.text_ready(lead.client)
        if ok:
            short = body.split("\nOpen it:")[0][:300] + (f"\n{base}{reverse('portal:lead', args=[lead.id])}" if base else "")
            for t in texts:
                to = twilio.e164(t)
                if to:
                    try:
                        twilio.send_text(tn.number, to, short)
                        n += 1
                    except Exception:
                        pass
    return n


def queue(lead):
    try:
        send_lead_alert.delay(lead.id)
    except Exception:
        send_lead_alert(lead.id)
