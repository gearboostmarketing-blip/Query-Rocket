"""Website chat: a bubble on the client's site, answered from Lead Rocket's inbox or the business's own login.

The visitor's page checks in every few seconds while the chat is open. If nobody answers within a couple of
minutes (or it's after hours), the chat asks how to reach them, so the conversation turns into a lead either way."""
import re
import secrets

from django.db import transaction
from django.utils import timezone

from . import hours as hours_
from . import leads, public
from .models import Activity, ChatMessage, ChatThread, Lead

MAX_MSG = 2000
CONTACT_ASK = "So we don't lose you: what's the best phone number or email to reach you?"


def staffed(widget, now=None):
    from .booking import tz_of
    return hours_.is_open(widget.chat_hours, tz_of(widget.client), now or timezone.now())


def say(thread, who, body, by=None):
    now = timezone.now()
    m = ChatMessage.objects.create(thread=thread, who=who, by=by, body=body[:MAX_MSG], at=now)
    ChatThread.objects.filter(id=thread.id).update(last_at=now)
    return m


def start(widget, body, page="", vid=""):
    now = timezone.now()
    t = ChatThread.objects.create(client=widget.client, token=secrets.token_urlsafe(24), vid=(vid or "")[:48], page=page[:500],
                                  started_at=now, last_at=now, visitor_seen_at=now)
    ChatMessage.objects.create(thread=t, who=ChatMessage.AUTO, body=widget.chat_greeting, at=now)
    visitor_says(t, widget, body)
    from . import alerts
    transaction.on_commit(lambda: alerts.chat_alert.delay(t.id))
    return t


EMAIL_IN = re.compile(r"[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,24}", re.I)
PHONE_IN = re.compile(r"(\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")


def visitor_says(thread, widget, body):
    body = (body or "").strip()[:MAX_MSG]
    if not body:
        return None
    m = say(thread, ChatMessage.VISITOR, body)
    # Contact details typed into the chat count, too.
    email = EMAIL_IN.search(body)
    phone = PHONE_IN.search(body)
    if (email or phone) and not thread.person_id:
        identify(thread, email=email.group(0) if email else "", phone=phone.group(0) if phone else "")
    elif thread.person_id:
        leads.log(thread.person, Activity.CHAT, "They chatted: " + body, lead=thread.lead)
        from . import automation
        automation.they_replied(thread.person, "chat")
    if not staffed(widget) and not thread.asked_contact and not thread.person_id:
        say(thread, ChatMessage.AUTO, widget.chat_away)
        ChatThread.objects.filter(id=thread.id).update(asked_contact=True)
        thread.asked_contact = True
    return m


def maybe_ask(thread, widget, now=None):
    """Nobody's answered for a while: ask how to reach them (once)."""
    if thread.asked_contact or thread.person_id:
        return False
    now = now or timezone.now()
    first = thread.messages.filter(who=ChatMessage.VISITOR).first()
    if not first or thread.messages.filter(who=ChatMessage.STAFF).exists():
        return False
    if (now - first.at).total_seconds() < widget.chat_ask_after * 60:
        return False
    if ChatThread.objects.filter(id=thread.id, asked_contact=False).update(asked_contact=True):
        say(thread, ChatMessage.AUTO, CONTACT_ASK)
        thread.asked_contact = True
        return True
    return False


def identify(thread, name="", email="", phone=""):
    """They left details: they're a person now, with a lead and the chat so far on its timeline."""
    person = public.person_from(thread.client, email, phone, name, how="chat", vid=thread.vid)
    if not person:
        return None
    lead = None
    first = thread.messages.filter(who=ChatMessage.VISITOR).first()
    if "crm" in (thread.client.areas or []):
        lead, _ = leads.ensure_lead(person, "chat", summary=first.body if first else "")
    thread.person, thread.lead = person, lead
    if name and not thread.name:
        thread.name = name[:120]
    thread.save(update_fields=["person", "lead", "name"])
    leads.log(person, Activity.CHAT, "Chat so far:\n" + transcript(thread), lead=lead)
    from . import automation
    transaction.on_commit(lambda: automation.fire("chat", lead=lead, person=person))
    return person


def staff_says(thread, body, user):
    body = (body or "").strip()[:MAX_MSG]
    if not body:
        return None
    m = say(thread, ChatMessage.STAFF, body, by=user)
    ChatThread.objects.filter(id=thread.id).update(staff_read_at=timezone.now())
    if thread.person_id:
        leads.log(thread.person, Activity.CHAT, "We replied in chat: " + body, lead=thread.lead, by=user)
        if thread.lead and thread.lead.stage == Lead.NEW:
            leads.set_stage(thread.lead, Lead.CONTACTED, by=user)
    return m


def transcript(thread, limit=60):
    out = []
    for m in thread.messages.all()[:limit]:
        who = {"visitor": "Visitor", "staff": (m.by.first_name or m.by.username) if m.by else "Team", "auto": "Auto"}[m.who]
        out.append(f"{who}: {m.body}")
    return "\n".join(out)


def public_messages(thread, after=0):
    return [{"id": m.id, "who": "me" if m.who == ChatMessage.VISITOR else "them",
             "name": (m.by.first_name if m.by and m.by.first_name else "") if m.who == ChatMessage.STAFF else "",
             "body": m.body, "at": m.at.isoformat()} for m in thread.messages.filter(id__gt=after).select_related("by")[:200]]
