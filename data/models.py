"""Data Rocket: first-party visitor data, collected on each client's own website and owned by the client.

Visitor: a browser on a client's site, known by a random id the client's site keeps (no fingerprinting).
Person:  someone who told the client who they are (a form, an order). Their earlier visits join them.
Event:   one thing that happened: a page view, a call or email click, a form, an order.

Personal details (email, phone) are stored encrypted, with a keyed hash for matching. Every row belongs to one
client; nothing is ever shared between clients.
"""
from django.db import models

from core.models import Client, Site


class Collector(models.Model):
    """Collection on one website, switched on per site and pushed to its WordPress plugin."""
    OFF, NOTICE, OPTIN = "off", "notice", "optin"
    CONSENT = [
        (NOTICE, "Notice: collect, with a small notice and a 'No thanks' choice"),
        (OPTIN, "Ask first: anonymous until the visitor agrees"),
        (OFF, "No banner: the site handles consent itself (window.qrConsent)"),
    ]
    site = models.OneToOneField(Site, on_delete=models.CASCADE, related_name="collector")
    enabled = models.BooleanField(default=False)
    consent_mode = models.CharField(max_length=10, choices=CONSENT, default=NOTICE)
    hub_url = models.URLField(blank=True)  # where the plugin sends events (this server)
    pushed_at = models.DateTimeField(null=True, blank=True)
    push_error = models.TextField(blank=True)
    last_event_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Collector for {self.site}"


class Person(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="people")
    email_enc = models.TextField(blank=True)
    email_hash = models.CharField(max_length=64, blank=True, db_index=True)
    phone_enc = models.TextField(blank=True)
    phone_hash = models.CharField(max_length=64, blank=True, db_index=True)
    name = models.CharField(max_length=200, blank=True)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    first_source = models.CharField(max_length=80, blank=True)
    first_medium = models.CharField(max_length=40, blank=True)
    first_campaign = models.CharField(max_length=120, blank=True)
    first_landing = models.CharField(max_length=500, blank=True)
    how_known = models.CharField(max_length=40, blank=True)  # form, order, import...
    do_not_sell = models.BooleanField(default=False)          # Global Privacy Control or an opt-out
    texts_off = models.BooleanField(default=False)            # replied STOP: no more texts, ever, unless they text START
    emails_off = models.BooleanField(default=False)           # opted out of follow-up emails from Lead Rocket
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-last_seen"]
        constraints = [
            models.UniqueConstraint(fields=["client", "email_hash"], condition=~models.Q(email_hash=""),
                                    name="one_person_per_client_email"),
        ]

    def __str__(self):
        return self.name or self.email or f"Person {self.pk}"

    @property
    def email(self):
        from core.crypto import decrypt
        return decrypt(self.email_enc) if self.email_enc else ""

    @property
    def phone(self):
        from core.crypto import decrypt
        return decrypt(self.phone_enc) if self.phone_enc else ""


class Visitor(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="visitors")
    vid = models.CharField(max_length=48)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="visitors")
    first_site = models.ForeignKey(Site, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    first_source = models.CharField(max_length=80, blank=True)
    first_medium = models.CharField(max_length=40, blank=True)
    first_campaign = models.CharField(max_length=120, blank=True)
    first_landing = models.CharField(max_length=500, blank=True)
    device = models.CharField(max_length=12, blank=True)
    gpc = models.BooleanField(default=False)
    anonymous = models.BooleanField(default=False)  # no consent yet: an id that only lasts the visit

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "vid"], name="one_visitor_per_client_vid")]
        indexes = [models.Index(fields=["client", "last_seen"])]


class Event(models.Model):
    PAGEVIEW, CALL, EMAIL, DIRECTIONS, OUTBOUND, FORM, ORDER, IDENTIFY = (
        "pageview", "call_click", "email_click", "directions", "outbound", "form", "order", "identify")
    KINDS = [(PAGEVIEW, "Page view"), (CALL, "Tapped to call"), (EMAIL, "Tapped to email"), (DIRECTIONS, "Got directions"),
             (OUTBOUND, "Left for another site"), (FORM, "Sent a form"), (ORDER, "Placed an order"), (IDENTIFY, "Identified")]
    CONVERSIONS = (CALL, EMAIL, DIRECTIONS, FORM, ORDER)
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="events")
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="events")
    visitor = models.ForeignKey(Visitor, on_delete=models.CASCADE, null=True, blank=True, related_name="events")
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="events")
    ts = models.DateTimeField()
    kind = models.CharField(max_length=20, choices=KINDS)
    session = models.CharField(max_length=24, blank=True)
    path = models.CharField(max_length=500, blank=True)
    title = models.CharField(max_length=300, blank=True)
    source = models.CharField(max_length=80, blank=True)
    medium = models.CharField(max_length=40, blank=True)
    campaign = models.CharField(max_length=120, blank=True)
    term = models.CharField(max_length=120, blank=True)
    value_cents = models.PositiveIntegerField(default=0)
    props = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-ts"]
        indexes = [models.Index(fields=["client", "ts"]), models.Index(fields=["client", "kind", "ts"])]

    @property
    def is_conversion(self):
        return self.kind in self.CONVERSIONS


class Metric(models.Model):
    """One number for one client on one day: the shared shape every area writes into (SEO, first-party, CRM, calls,
    AIEO, and later Local, Social, Email and Ads). Reports, dashboards and benchmarks read only from here.

    source: seo, web, crm, calls, aieo, local, social, email, ads
    metric: e.g. clicks, impressions, sessions, visitors, leads, won_value_cents, calls, missed_calls, score
    dim:    an optional breakdown: a channel (organic, ai, social...), a platform (facebook, linkedin), or "" for the total
    """
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="metrics")
    date = models.DateField()
    source = models.CharField(max_length=12)
    metric = models.CharField(max_length=40)
    dim = models.CharField(max_length=60, blank=True, default="")
    value = models.FloatField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "date", "source", "metric", "dim"], name="one_metric_per_day")]
        indexes = [models.Index(fields=["client", "source", "metric", "date"])]


class ReportSettings(models.Model):
    """What goes in a client's monthly marketing report, who gets it, and when the draft is made.
    A draft is never sent on its own: a person reviews it and presses Send."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="report_settings")
    sections = models.JSONField(default=list, blank=True)       # section keys in order (see data/report.py SECTIONS)
    numbers = models.JSONField(default=list, blank=True)        # ["source:metric", …] for the headline numbers
    recipients = models.TextField(blank=True)                   # comma separated
    draft_day = models.PositiveSmallIntegerField(default=3)     # day of the month the draft is made (0 = only by hand)
    updated_at = models.DateTimeField(auto_now=True)


class Report(models.Model):
    """One month's report for a client: numbers frozen when made, a note from the team, then sent."""
    DRAFT, SENT = "draft", "sent"
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="marketing_reports")
    month = models.DateField()
    data = models.JSONField(default=dict)
    note = models.TextField(blank=True)
    status = models.CharField(max_length=6, default=DRAFT)
    token = models.CharField(max_length=40, unique=True)
    made_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_by = models.CharField(max_length=150, blank=True)
    sent_to = models.TextField(blank=True)
    views = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-month"]
        constraints = [models.UniqueConstraint(fields=["client", "month"], name="one_marketing_report_per_month")]
