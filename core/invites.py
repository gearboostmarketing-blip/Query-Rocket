"""Team invites: an emailed one-time link where a new person sets their own login."""
import hashlib
import re
import secrets
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from . import conf
from .models import Invite


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(invite):
    """Give the invite a fresh link (old links stop working) and seven more days."""
    token = secrets.token_urlsafe(32)
    invite.token_hash = _hash(token)
    invite.expires_at = timezone.now() + timedelta(days=Invite.DAYS)
    return token


def create(email, name="", is_staff=False, invited_by=None, areas=None):
    from .areas import DEFAULT_CLIENT_AREAS
    Invite.objects.filter(email__iexact=email, accepted_at__isnull=True).delete()  # one open invite per address
    inv = Invite(email=email.strip(), name=name.strip(), is_staff=is_staff, invited_by=invited_by,
                 areas=list(DEFAULT_CLIENT_AREAS if areas is None else areas))
    token = new_token(inv)
    inv.save()
    return inv, token


def find(token):
    if not token or len(token) > 100:
        return None
    return Invite.objects.filter(token_hash=_hash(token)).first()


def link(request, token):
    return request.build_absolute_uri(reverse("invite_accept", args=[token]))


def send(invite, url):
    """Email the link. Returns (sent, note); sent is False when no mail server is set up."""
    who = invite.invited_by.get_full_name() or invite.invited_by.get_username() if invite.invited_by else "GearBoost"
    ctx = {"invite": invite, "url": url, "who": who, "days": Invite.DAYS}
    subject = (f"See your leads and calls for {invite.client.name}" if invite.client_id else f"{who} invited you to Query Rocket")
    msg = EmailMultiAlternatives(subject,
                                 render_to_string("core/email_invite.txt", ctx),
                                 conf.get("DEFAULT_FROM_EMAIL"), [invite.email], connection=conf.mail_connection())
    msg.attach_alternative(render_to_string("core/email_invite.html", ctx), "text/html")
    msg.send()
    invite.sent_at = timezone.now()
    invite.save(update_fields=["sent_at"])
    return conf.email_configured()


def suggest_username(invite):
    base = re.sub(r"[^a-z0-9._-]", "", invite.email.split("@")[0].lower())[:30] or "user"
    name, n = base, 2
    while User.objects.filter(username__iexact=name).exists():
        name, n = f"{base}{n}", n + 1
    return name
