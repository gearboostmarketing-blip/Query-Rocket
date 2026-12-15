"""SES tells us (through Amazon SNS) when an email is delivered, opened, clicked, bounced or marked as spam."""
import base64
import json
import re
from urllib.parse import urlparse

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from django.core.cache import cache
from django.utils import timezone

from .models import Send, Subscription

TRANSPORT = None
CERT_HOST = re.compile(r"^sns\.[a-z0-9-]+\.amazonaws\.com$")


def _canonical(msg):
    if msg.get("Type") == "Notification":
        keys = ["Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type"]
    else:
        keys = ["Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type"]
    return "".join(f"{k}\n{msg[k]}\n" for k in keys if k in msg).encode()


def verify(msg):
    """Check Amazon's signature on an SNS message. The certificate must come from an sns.*.amazonaws.com https URL."""
    url = msg.get("SigningCertURL", "")
    u = urlparse(url)
    if u.scheme != "https" or not CERT_HOST.match(u.hostname or "") or not u.path.endswith(".pem"):
        return False
    pem = cache.get("sns-cert:" + url)
    if pem is None:
        with httpx.Client(timeout=10, transport=TRANSPORT) as h:
            r = h.get(url)
        if r.status_code != 200:
            return False
        pem = r.content
        cache.set("sns-cert:" + url, pem, 3600)
    cert = x509.load_pem_x509_certificate(pem)
    algo = hashes.SHA256() if msg.get("SignatureVersion") == "2" else hashes.SHA1()
    try:
        cert.public_key().verify(base64.b64decode(msg.get("Signature", "")), _canonical(msg), padding.PKCS1v15(), algo)
        return True
    except Exception:
        return False


def confirm(msg):
    url = msg.get("SubscribeURL", "")
    u = urlparse(url)
    if u.scheme == "https" and CERT_HOST.match(u.hostname or ""):
        with httpx.Client(timeout=10, transport=TRANSPORT) as h:
            h.get(url)


def apply(event):
    """Update the send (and suppress the address when it bounced for good or was marked as spam)."""
    kind = event.get("eventType") or event.get("notificationType")
    mid = (event.get("mail") or {}).get("messageId", "")
    row = Send.objects.filter(message_id=mid).select_related("person").first() if mid else None
    if not row:
        return "unknown"
    now = timezone.now()
    suppress = None
    if kind == "Delivery":
        row.delivered = True
    elif kind == "Open":
        from .reporting import mail_app
        app, device, machine = mail_app((event.get("open") or {}).get("userAgent", ""))
        row.open_count += 1
        if not row.opened_at:
            row.opened_at = now
            row.mail_app, row.device, row.machine_open = app, device, machine
        elif row.machine_open and not machine:
            # a person opened it after Apple's proxy did: it's a real open
            row.mail_app, row.device, row.machine_open = app, device, False
    elif kind == "Click":
        from .reporting import mail_app
        row.clicked_at = row.clicked_at or now
        row.opened_at = row.opened_at or now
        row.click_count += 1
        if row.machine_open or not row.mail_app:
            app, device, _ = mail_app((event.get("click") or {}).get("userAgent", ""))
            row.mail_app, row.device, row.machine_open = app or row.mail_app, device or row.device, False
        link = str((event.get("click") or {}).get("link") or "")[:2000]
        if link.startswith(("http://", "https://")):
            from .models import Click
            Click.objects.create(send=row, url=link, at=now)
    elif kind == "Bounce":
        if (event.get("bounce") or {}).get("bounceType") == "Permanent":
            row.bounced, suppress = True, Subscription.BOUNCED
    elif kind == "Complaint":
        row.complained, suppress = True, Subscription.COMPLAINED
    row.save()
    if suppress:
        Subscription.objects.filter(client=row.client, person=row.person).update(status=suppress)
    return kind or "?"
