"""Customer email replies, received by Amazon SES on the replies domain and passed to us through SNS.

Emails Lead Rocket sends (by hand or from Automations) carry a Reply-To like reply+<signed person>@replies.example.com.
When the customer answers: the email lands on the lead's timeline, automatic follow-ups stop, Automations listening
for "Someone emails the business" run (the email auto-reply), and the business gets the email forwarded, with Reply-To
set to the customer so answering works as usual."""
import email
import json
import re
from email import policy
from email.utils import parseaddr

from django.core.mail import EmailMessage
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core import conf
from data.models import Person

from . import alerts, automation, leads, notify
from .models import Activity

MAX_BODY = 20000
QUOTE_START = re.compile(r"^(On .{5,200}wrote:|-{2,}\s*Original Message\s*-{2,}|From: .+|Sent from my \w+)", re.M | re.I)


def strip_quoted(text):
    """Just what they wrote, without the email they're answering."""
    text = (text or "").replace("\r\n", "\n")
    m = QUOTE_START.search(text)
    if m:
        text = text[:m.start()]
    lines = [ln for ln in text.split("\n") if not ln.startswith(">")]
    return "\n".join(lines).strip()[:MAX_BODY]


def automatic(msg):
    """Out-of-office replies, bounces and mailing lists: never answer those (it loops)."""
    auto = (msg.get("Auto-Submitted") or "no").lower()
    prec = (msg.get("Precedence") or "").lower()
    frm = parseaddr(msg.get("From") or "")[1].lower()
    return (auto != "no" or prec in ("bulk", "junk", "list", "auto_reply") or msg.get("X-Autoreply") or msg.get("X-Autorespond")
            or msg.get("List-Id") or re.match(r"^(mailer-daemon|postmaster|no-?reply|do-?not-?reply)@", frm))


def body_of(msg):
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = re.sub(r"<(br|/p|/div)[^>]*>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", "", text)
        import html as h
        text = h.unescape(text)
    return text


def handle(notification):
    """One SES receipt notification. Returns what happened, for the response and the tests."""
    receipt = notification.get("receipt") or {}
    if (receipt.get("spamVerdict") or {}).get("status") == "FAIL" or (receipt.get("virusVerdict") or {}).get("status") == "FAIL":
        return "spam"
    raw = notification.get("content")
    if not raw:
        return "no content (set the SES action to SNS with UTF-8 encoding)"
    msg = email.message_from_string(raw, policy=policy.default)
    targets = (notification.get("mail") or {}).get("destination") or []
    targets += [a for _, a in email.utils.getaddresses(msg.get_all("To", []) + msg.get_all("Cc", []))]
    pid = next((p for p in (notify.read_reply_address(t) for t in targets) if p), None)
    person = Person.objects.select_related("client").filter(id=pid).first() if pid else None
    if not person:
        return "unknown address"
    subject = str(msg.get("Subject") or "")[:200]
    text = strip_quoted(body_of(msg))
    lead = leads.open_lead(person)
    leads.log(person, Activity.EMAIL, f"They emailed: {subject}\n\n{text}", lead=lead)
    automation.they_replied(person, "email")
    if not automatic(msg):
        automation.fire("emailed", lead=lead, person=person)
    _forward(person, msg, subject, text)
    return "ok"


def _forward(person, msg, subject, text):
    """The business still gets the email in its own inbox."""
    client = person.client
    to, _ = alerts.recipients(client)
    from . import messaging
    ok, dom = messaging.email_ready(client)
    if ok and dom.reply_to:
        to = sorted(set(to) | {dom.reply_to})
    if not to or not conf.email_configured():
        return 0
    sender = parseaddr(msg.get("From") or "")
    who = sender[0] or sender[1]
    body = f"{who} replied:\n\n{text}\n\n—\nReply to this email to answer {who} directly."
    if leads.open_lead(person):
        body += f"\nLead: {notify.base_url()}/crm/leads/{leads.open_lead(person).id}/"
    EmailMessage(f"Re: {subject}" if not subject.lower().startswith("re:") else subject, body, conf.get("DEFAULT_FROM_EMAIL"), to,
                 reply_to=[sender[1]] if sender[1] else None, connection=conf.mail_connection()).send()
    return len(to)


@csrf_exempt
@require_POST
def ses_inbound(request):
    from mailrocket import events
    try:
        msg = json.loads(request.body)
    except ValueError:
        return HttpResponse("bad json", status=400)
    if not events.verify(msg):
        return HttpResponse("bad signature", status=403)
    if msg.get("Type") == "SubscriptionConfirmation":
        events.confirm(msg)
        return HttpResponse("confirmed")
    try:
        inner = json.loads(msg.get("Message", "{}"))
    except ValueError:
        return HttpResponse("ignored")
    return HttpResponse(handle(inner))
