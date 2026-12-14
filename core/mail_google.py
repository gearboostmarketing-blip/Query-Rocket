"""Django email backend that sends through a connected Google account's Gmail (HTTPS API).

Used when Master setup, Email, "Send with" is "Your Google account". No SMTP and no extra email service:
mail goes out from your own Google Workspace / Gmail address, with your domain's existing SPF and DKIM.
"""
from email.utils import parseaddr

from django.core.mail.backends.base import BaseEmailBackend


def sending_account(from_email=""):
    """The connected Google account that may send: the one matching the From address, else the first allowed one."""
    from .models import GoogleAccount
    allowed = GoogleAccount.objects.filter(can_send_mail=True).order_by("id")
    addr = parseaddr(from_email or "")[1].lower()
    return (addr and allowed.filter(email__iexact=addr).first()) or allowed.first()


class GmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        from . import google
        sent = 0
        for msg in email_messages:
            if not msg.recipients():
                continue
            account = sending_account(msg.from_email)
            try:
                if account is None:
                    raise google.GoogleError("No connected Google account is allowed to send email yet. "
                                             "Click 'Allow sending' in Master setup, Email.")
                google.send_raw_email(account, msg.message().as_bytes(linesep="\r\n"))
                sent += 1
            except Exception:
                if not self.fail_silently:
                    raise
        return sent
