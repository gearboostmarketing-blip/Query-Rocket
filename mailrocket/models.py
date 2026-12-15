"""Mail Rocket: email marketing for each client, sent through Amazon SES from the client's own verified domain.

Only people who opted in are emailed; every email carries a one-click unsubscribe and the business's address; bounces
and complaints suppress the address for good; a client whose list goes bad is paused before it hurts anyone else.
"""
from django.db import models

from core.models import Client
from data.models import Person


class SendingDomain(models.Model):
    PENDING, VERIFIED, FAILED = "pending", "verified", "failed"
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="sending_domains")
    domain = models.CharField(max_length=200, unique=True)        # e.g. mail.godscountrymaples.com
    from_name = models.CharField(max_length=120, blank=True)
    from_local = models.CharField(max_length=64, default="hello")  # hello@mail.example.com
    reply_to = models.EmailField(blank=True)
    status = models.CharField(max_length=10, default=PENDING)
    dkim_tokens = models.JSONField(default=list, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)

    @property
    def from_address(self):
        return f"{self.from_local}@{self.domain}"


class Settings(models.Model):
    """Per client: the postal address every email must carry, and whether sending is paused."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="mail_settings")
    postal_address = models.CharField(max_length=300, blank=True)
    paused = models.BooleanField(default=False)
    paused_reason = models.CharField(max_length=300, blank=True)


class Subscription(models.Model):
    SUBSCRIBED, UNSUBSCRIBED, BOUNCED, COMPLAINED = "subscribed", "unsubscribed", "bounced", "complained"
    STATUSES = [(SUBSCRIBED, "Subscribed"), (UNSUBSCRIBED, "Unsubscribed"), (BOUNCED, "Bounced"), (COMPLAINED, "Marked as spam")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="subscriptions")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="subscriptions")
    status = models.CharField(max_length=12, choices=STATUSES, default=SUBSCRIBED)
    source = models.CharField(max_length=80, blank=True)       # form name, import, manual
    consented_at = models.DateTimeField()                      # when they said yes (the record of consent)
    changed_at = models.DateTimeField(auto_now=True)
    tags = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "person"], name="one_subscription_per_person")]


class Design(models.Model):
    """An email's content (see doc.py). Used by campaigns and automation steps. `blocks` is the older flat format."""
    subject = models.CharField(max_length=200, blank=True)
    preheader = models.CharField(max_length=200, blank=True)
    blocks = models.JSONField(default=list, blank=True)
    doc = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)
    updated_by = models.CharField(max_length=150, blank=True)


class Brand(models.Model):
    """A client's email look: logo, colours, font, social links. New emails start from it."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="email_brand")
    logo = models.URLField(max_length=1000, blank=True)
    logo_wp_id = models.PositiveBigIntegerField(default=0)
    style = models.JSONField(default=dict, blank=True)     # doc.clean_style keys
    social = models.JSONField(default=list, blank=True)    # [{"net", "url"}]
    review_url = models.URLField(max_length=1000, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class SavedTemplate(models.Model):
    """A whole email saved to start others from. No client means every client can use it (agency templates)."""
    client = models.ForeignKey(Client, on_delete=models.CASCADE, null=True, blank=True, related_name="email_templates")
    name = models.CharField(max_length=120)
    subject = models.CharField(max_length=200, blank=True)
    preheader = models.CharField(max_length=200, blank=True)
    doc = models.JSONField(default=dict)
    created_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]


class SavedSection(models.Model):
    """A row (with its columns and blocks) saved to drop into other emails: a footer, a team photo strip, an offer box."""
    client = models.ForeignKey(Client, on_delete=models.CASCADE, null=True, blank=True, related_name="email_sections")
    name = models.CharField(max_length=120)
    row = models.JSONField(default=dict)
    created_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]


class Campaign(models.Model):
    DRAFT, SCHEDULED, SENDING, SENT, STOPPED = "draft", "scheduled", "sending", "sent", "stopped"
    STATUSES = [(DRAFT, "Draft"), (SCHEDULED, "Scheduled"), (SENDING, "Sending"), (SENT, "Sent"), (STOPPED, "Stopped")]
    AUDIENCES = [("all", "Everyone subscribed"), ("customers", "Customers (won or ordered)"), ("leads", "Leads not yet customers"),
                 ("engaged", "Opened or clicked in the last 90 days"), ("quiet", "No activity in 90 days"), ("tag", "People with a tag"),
                 ("custom", "Custom: people who match rules")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="campaigns")
    name = models.CharField(max_length=200)
    design = models.OneToOneField(Design, on_delete=models.CASCADE, related_name="campaign")
    domain = models.ForeignKey(SendingDomain, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    audience = models.CharField(max_length=12, choices=AUDIENCES, default="all")
    tag = models.CharField(max_length=60, blank=True)
    rules = models.JSONField(default=list, blank=True)    # custom audience, see sending.RULES
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT)
    send_at = models.DateTimeField(null=True, blank=True)
    # A/B subject test: ab_pct% get A or B, then the winner goes to everyone else after ab_hours.
    subject_b = models.CharField(max_length=200, blank=True)
    ab_pct = models.PositiveSmallIntegerField(default=0)
    ab_hours = models.PositiveSmallIntegerField(default=4)
    ab_metric = models.CharField(max_length=8, default="opens")
    ab_winner = models.CharField(max_length=1, blank=True)
    ab_test_sent_at = models.DateTimeField(null=True, blank=True)
    resend_of = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="resends")
    heartbeat_at = models.DateTimeField(null=True, blank=True)   # a sending worker's last sign of life
    sent_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Send(models.Model):
    """One email to one person (a campaign or an automation step). Unique, so nobody gets the same one twice."""
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="email_sends")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="email_sends")
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, null=True, blank=True, related_name="sends")
    step = models.ForeignKey("AutomationStep", on_delete=models.CASCADE, null=True, blank=True, related_name="sends")
    message_id = models.CharField(max_length=200, blank=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    delivered = models.BooleanField(default=False)
    opened_at = models.DateTimeField(null=True, blank=True)
    clicked_at = models.DateTimeField(null=True, blank=True)
    bounced = models.BooleanField(default=False)
    complained = models.BooleanField(default=False)
    error = models.CharField(max_length=300, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    variant = models.CharField(max_length=1, blank=True)   # "a" or "b" in an A/B subject test
    open_count = models.PositiveIntegerField(default=0)
    click_count = models.PositiveIntegerField(default=0)
    mail_app = models.CharField(max_length=30, blank=True)
    device = models.CharField(max_length=20, blank=True)
    machine_open = models.BooleanField(default=False)     # opened by Apple's privacy proxy, not a person

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["campaign", "person"], condition=models.Q(campaign__isnull=False), name="one_campaign_send"),
            models.UniqueConstraint(fields=["step", "person"], condition=models.Q(step__isnull=False), name="one_step_send"),
        ]


class Automation(models.Model):
    TRIGGERS = [("signup", "Someone subscribes"), ("won", "A lead is won"), ("order", "Someone orders online"),
                ("tag", "A tag is added")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="automations")
    name = models.CharField(max_length=200)
    trigger = models.CharField(max_length=10, choices=TRIGGERS, default="signup")
    trigger_value = models.CharField(max_length=80, blank=True)   # a form name or a tag, when it matters
    domain = models.ForeignKey(SendingDomain, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)


class AutomationStep(models.Model):
    automation = models.ForeignKey(Automation, on_delete=models.CASCADE, related_name="steps")
    order = models.PositiveSmallIntegerField(default=0)
    wait_days = models.PositiveSmallIntegerField(default=0)   # after the trigger (step 1) or the previous step
    design = models.OneToOneField(Design, on_delete=models.CASCADE, related_name="step")

    class Meta:
        ordering = ["order", "id"]


class Enrollment(models.Model):
    automation = models.ForeignKey(Automation, on_delete=models.CASCADE, related_name="enrollments")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="enrollments")
    next_step = models.PositiveSmallIntegerField(default=0)    # index into the automation's steps
    next_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["automation", "person"], name="one_enrollment")]


class Click(models.Model):
    """Which link someone clicked (from SES click events), for the per-link report."""
    send = models.ForeignKey(Send, on_delete=models.CASCADE, related_name="clicks")
    url = models.URLField(max_length=2000)
    at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["send", "url"])]
