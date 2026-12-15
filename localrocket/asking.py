"""Asking a happy customer for a Google review. Always a person's decision, never automatic: the marketer once they
know the job went well, or the business itself from its own Lead Rocket login. Each customer is asked once."""
from django.core.mail import EmailMessage
from django.utils import timezone

from core import conf

from .models import Review, ReviewRequest, ReviewSettings


class CantAsk(Exception):
    pass


def settings_for(client):
    s, _ = ReviewSettings.objects.get_or_create(client=client)
    return s


def link_for(client):
    from .views import review_link
    return review_link(client)


def text_for(lead):
    s = settings_for(lead.client)
    first = (lead.person.name or "").split(" ")[0] or "there"
    fill = lambda t: (t or "").replace("{first_name}", first).replace("{business}", lead.client.name).replace("{link}", link_for(lead.client))
    return fill(s.email_subject)[:150], fill(s.message)[:1000]


def asked(lead):
    return ReviewRequest.objects.filter(client=lead.client, person=lead.person).order_by("-sent_at").first()


def ask(lead, channel, user, again=False):
    """Send the ask. Raises CantAsk with a plain reason."""
    from crm import leads as crm_leads
    from crm import messaging, twilio
    from crm.models import Activity
    client, p = lead.client, lead.person
    if not link_for(client):
        raise CantAsk("Link the client's Google Business Profile in Local Rocket first, so there's a review link to send.")
    if asked(lead) and not again:
        raise CantAsk(f"{p} was already asked.")
    subject, body = text_for(lead)
    if channel == "text":
        ok, tn = messaging.text_ready(client)
        if not ok:
            raise CantAsk("Texting needs a tracking number and registered texting (Lead Rocket → Setup).")
        if not p.phone:
            raise CantAsk("There's no phone number for them.")
        twilio.send_text(tn.number, twilio.e164(p.phone), body)
    else:
        if not p.email:
            raise CantAsk("There's no email address for them.")
        ok, dom = messaging.email_ready(client)
        if ok:  # from the business's own domain
            from mailrocket import ses
            ses.client().send_email(FromEmailAddress=f"{client.name} <{dom.from_address}>", Destination={"ToAddresses": [p.email]},
                                    ReplyToAddresses=[dom.reply_to] if dom.reply_to else [],
                                    Content={"Simple": {"Subject": {"Data": subject, "Charset": "UTF-8"},
                                                        "Body": {"Text": {"Data": body, "Charset": "UTF-8"}}}})
        else:
            EmailMessage(subject, body, conf.get("DEFAULT_FROM_EMAIL"), [p.email], connection=conf.mail_connection()).send()
    req = ReviewRequest.objects.create(client=client, person=p, lead=lead, channel=channel, sent_by=user if getattr(user, "is_authenticated", False) else None)
    crm_leads.log(p, Activity.TEXT if channel == "text" else Activity.EMAIL, "Asked for a Google review", lead=lead,
                  by=user if getattr(user, "is_authenticated", False) else None)
    return req


def to_ask(client, days=120):
    """Won jobs in the last few months whose customer hasn't been asked yet."""
    from crm.models import Lead
    since = timezone.now() - timezone.timedelta(days=days)
    done = set(ReviewRequest.objects.filter(client=client).values_list("person_id", flat=True))
    return [l for l in Lead.objects.filter(client=client, stage=Lead.WON, closed_at__gte=since).select_related("person").order_by("-closed_at")
            if l.person_id not in done]


def reviewed_after(req):
    """A review that probably came from this ask: same first name, posted after it, within 30 days."""
    first = (req.person.name or "").split(" ")[0].lower()
    if not first:
        return None
    for r in Review.objects.filter(client=req.client, created_at__gte=req.sent_at, created_at__lte=req.sent_at + timezone.timedelta(days=30)):
        if (r.author or "").lower().startswith(first):
            return r
    return None
