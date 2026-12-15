"""Sending to a client's customer (not marketing lists): confirmations, reminders and follow-ups.

Email goes from the client's verified Mail Rocket domain when there is one, otherwise from the agency's mail with the
business's name on it. Texts go from the client's tracking number and only when texting is registered.
Opt-outs are always honoured: STOP for texts, the unsubscribe link for follow-up emails."""
import re
from email.utils import formataddr
from html import escape

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives

from core import conf

from . import messaging, twilio

STOP_LINE = "Reply STOP to opt out."


class NotSent(Exception):
    pass


def base_url():
    return f"https://{settings.DOMAIN}" if settings.DOMAIN else "http://localhost:8000"


def optout_url(person):
    return f"{base_url()}/w/optout/{signing.dumps({'p': person.id}, salt='crm-optout')}/"


def read_optout(token):
    try:
        return signing.loads(token, salt="crm-optout", max_age=60 * 60 * 24 * 365 * 3).get("p")
    except signing.BadSignature:
        return None


def reply_address(person, fallback=""):
    """Where replies go: through Query Rocket (so they land on the lead and stop follow-ups) when inbound email is set
    up, otherwise straight to the business."""
    dom = conf.get("INBOUND_EMAIL_DOMAIN")
    if dom:
        tag = signing.dumps(person.id, salt="crm-reply", compress=True).replace(":", ".")
        return f"reply+{tag}@{dom}"
    return fallback


def read_reply_address(addr):
    m = re.search(r"reply\+([^@\s<>]+)@", addr or "")
    if not m:
        return None
    try:
        return signing.loads(m.group(1).replace(".", ":"), salt="crm-reply")
    except signing.BadSignature:
        return None


def html_of(text):
    return ('<div style="font:15px/1.6 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#222;max-width:600px">' +
            "".join(f"<p>{escape(p).replace(chr(10), '<br>')}</p>" for p in re.split(r"\n\s*\n", text.strip())) + "</div>")


def email(person, subject, text, *, marketing=False, attachments=(), signer=""):
    """Send one email to the person. `marketing` adds the opt-out line (follow-ups); confirmations don't need it."""
    client = person.client
    to = person.email
    if not to:
        raise NotSent("No email address.")
    if marketing and person.emails_off:
        raise NotSent("They opted out of follow-up emails.")
    from mailrocket.models import Settings as MailSettings
    ok, dom = messaging.email_ready(client)
    alerts_to = ""
    from .models import AlertSettings
    al = AlertSettings.objects.filter(client=client).first()
    if al and al.emails:
        alerts_to = al.emails[0]
    business_reply = (dom.reply_to if ok and dom.reply_to else "") or alerts_to
    reply_to = reply_address(person, business_reply)
    body = text.strip()
    if signer:
        body += f"\n\n{signer}"
    footer = ""
    if marketing:
        ms = MailSettings.objects.filter(client=client).first()
        addr = ms.postal_address if ms else ""
        footer = f"\n\n--\n{client.name}{(' · ' + addr) if addr else ''}\nDon't want these emails? {optout_url(person)}"
    plain = body + footer
    html = html_of(body)
    if footer:
        html += ('<p style="font:12px/1.5 Arial,sans-serif;color:#888;margin-top:28px">' + escape(client.name) +
                 (f" · {escape(addr)}" if addr else "") + f' · <a href="{escape(optout_url(person))}" style="color:#888">Stop these emails</a></p>')
    if ok:
        # From the client's own verified domain through SES, as one raw message (keeps attachments like .ics).
        from mailrocket import ses
        sender = formataddr((dom.from_name or client.name, dom.from_address))
        msg = EmailMultiAlternatives(subject[:200], plain, sender, [to], reply_to=[reply_to] if reply_to else None)
        if marketing:
            msg.extra_headers["List-Unsubscribe"] = f"<{optout_url(person)}>"
            msg.extra_headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        msg.attach_alternative(html, "text/html")
        for name, content, mime in attachments:
            msg.attach(name, content, mime)
        ses.client().send_email(FromEmailAddress=sender, Destination={"ToAddresses": [to]},
                                Content={"Raw": {"Data": msg.message().as_bytes()}})
        return "ses"
    else:
        if not conf.email_configured():
            raise NotSent("Email isn't set up yet (Settings → Email, or a Mail Rocket sending domain).")
        frm = conf.get("DEFAULT_FROM_EMAIL") or "no-reply@localhost"
        m = re.search(r"<([^>]+)>", frm)
        sender = formataddr((client.name, m.group(1) if m else frm))
        msg = EmailMultiAlternatives(subject[:200], plain, sender, [to], reply_to=[reply_to] if reply_to else None,
                                     connection=conf.mail_connection())
    if marketing:
        msg.extra_headers["List-Unsubscribe"] = f"<{optout_url(person)}>"
    msg.attach_alternative(html, "text/html")
    for name, content, mime in attachments:
        msg.attach(name, content, mime)
    msg.send()
    return "mail"


def text(person, body, *, add_stop=False):
    client = person.client
    if person.texts_off:
        raise NotSent("They replied STOP to texts.")
    ok, tn = messaging.text_ready(client)
    if not ok:
        raise NotSent("Texting isn't set up for this client (tracking number + registered texting).")
    to = twilio.e164(person.phone or "")
    if not to:
        raise NotSent("No phone number.")
    body = body.strip()
    if add_stop and STOP_LINE.lower() not in body.lower():
        body = f"{body} {STOP_LINE}"
    twilio.send_text(tn.number, to, body[:600])
    return body
