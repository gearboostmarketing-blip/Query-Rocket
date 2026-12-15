"""Answering a lead from the lead page: a text from the business's tracking number, or an email from its own domain.
Every message is logged on the lead's timeline and counts as a reply."""
import re
from html import escape

from django.utils import timezone

from . import leads, twilio
from .models import Activity, Lead, PhoneSettings, TrackingNumber


class CantSend(Exception):
    pass


def fill(text, lead):
    first = (lead.person.name or "").split(" ")[0]
    return (text or "").replace("{first_name}", first or "there").replace("{business}", lead.client.name)


def text_ready(client):
    ps = PhoneSettings.objects.filter(client=client).first()
    tn = TrackingNumber.objects.filter(client=client, active=True).order_by("id").first()
    return bool(ps and ps.texting_registered and tn and twilio.configured()), tn


def email_ready(client):
    from mailrocket.models import SendingDomain
    from mailrocket import ses
    d = SendingDomain.objects.filter(client=client, status="verified").first()
    return bool(d and ses.configured()), d


def send_text(lead, body, by=None):
    ok, tn = text_ready(lead.client)
    if not ok:
        raise CantSend("Texting needs a tracking number and registered texting (Lead Rocket → Setup).")
    to = twilio.e164(lead.person.phone or "")
    if not to:
        raise CantSend("There's no phone number for them.")
    body = fill(body, lead).strip()[:600]
    if not body:
        raise CantSend("Write the message first.")
    twilio.send_text(tn.number, to, body)
    _done(lead, Activity.TEXT, "We texted: " + body, by)


def send_email(lead, subject, body, by=None):
    from mailrocket import ses
    ok, dom = email_ready(lead.client)
    if not ok:
        raise CantSend("Email needs a verified sending domain (Mail Rocket → Setup).")
    to = lead.person.email or ""
    if not to:
        raise CantSend("There's no email address for them.")
    body, subject = fill(body, lead).strip(), fill(subject, lead).strip()[:150] or f"Following up from {lead.client.name}"
    if not body:
        raise CantSend("Write the message first.")
    signer = (by.get_full_name() or by.get_username()) if by else lead.client.name
    text = f"{body}\n\n{signer}\n{lead.client.name}"
    html = ('<div style="font:15px/1.6 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#222">' +
            "".join(f"<p>{escape(p).replace(chr(10), '<br>')}</p>" for p in re.split(r"\n\s*\n", text)) + "</div>")
    from . import notify
    reply_to = notify.reply_address(lead.person, dom.reply_to or (by.email if by and by.email else ""))
    # One-to-one replies aren't marketing: no list, no unsubscribe link; the reply goes to the business.
    ses.client().send_email(FromEmailAddress=f"{signer} at {lead.client.name} <{dom.from_address}>", Destination={"ToAddresses": [to]},
                            ReplyToAddresses=[reply_to] if reply_to else [],
                            Content={"Simple": {"Subject": {"Data": subject, "Charset": "UTF-8"},
                                                "Body": {"Html": {"Data": html, "Charset": "UTF-8"}, "Text": {"Data": text, "Charset": "UTF-8"}}}})
    _done(lead, Activity.EMAIL, f"We emailed: {subject}\n\n{body}", by)


def _done(lead, kind, body, by):
    leads.log(lead.person, kind, body, lead=lead, by=by)
    if lead.stage == Lead.NEW:
        leads.set_stage(lead, Lead.CONTACTED, by=by)
    elif not lead.first_response_at:
        leads.responded(lead)


def thread(lead):
    """Texts both ways, oldest first, for the conversation view."""
    out = []
    for a in lead.person.crm_activity.filter(kind=Activity.TEXT).order_by("at")[:200]:
        theirs = a.body.startswith("They texted: ")
        out.append({"at": a.at, "theirs": theirs, "body": a.body.split(": ", 1)[1] if ": " in a.body else a.body,
                    "by": a.by})
    return out
