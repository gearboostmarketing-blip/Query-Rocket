"""Billing: who pays, how much, and the monthly invoices sent through Stripe.

Two ways a client is billed, set per agency:
  * own     – GearBoost bills each client directly, at a price set by hand per client.
  * partner – the agency (e.g. Cache Copy & SEO) gets one invoice for all its clients, at wholesale rates by SEO plan.
Either way, each site after the first costs extra (default $35).

Invoices are made once per payer per month. Query Rocket creates them as drafts in Stripe for an owner to review,
then sends them; Stripe emails the payer a link to pay and tells us (webhook) when it's paid or fails.
"""
from datetime import date

from django.db import models

from core.models import Agency, Client


def month_start(d=None):
    d = d or date.today()
    return d.replace(day=1)


class AgencyBilling(models.Model):
    OWN, PARTNER = "own", "partner"
    MODES = [(OWN, "Bill each client directly"), (PARTNER, "Bill the agency, wholesale")]
    agency = models.OneToOneField(Agency, on_delete=models.CASCADE, related_name="billing")
    mode = models.CharField(max_length=10, choices=MODES, default=OWN)
    # Wholesale rates (partner mode), per client per month, in cents.
    rate_essentials_cents = models.PositiveIntegerField(default=7500)
    rate_growth_cents = models.PositiveIntegerField(default=8500)
    rate_authority_cents = models.PositiveIntegerField(default=12000)
    extra_site_cents = models.PositiveIntegerField(default=3500)
    bill_name = models.CharField(max_length=200, blank=True)
    bill_email = models.EmailField(blank=True)
    stripe_customer_id = models.CharField(max_length=80, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def rate_for(self, tier):
        return {"essentials": self.rate_essentials_cents, "growth": self.rate_growth_cents,
                "authority": self.rate_authority_cents}.get(tier, self.rate_essentials_cents)

    @property
    def payer_name(self):
        return self.bill_name or self.agency.name

    def __str__(self):
        return f"{self.agency} ({self.get_mode_display()})"


class ClientBilling(models.Model):
    """What a directly billed client pays. Price 0 means not billed yet."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="billing")
    price_cents = models.PositiveIntegerField(default=0)
    extra_site_cents = models.PositiveIntegerField(default=3500)
    included_sites = models.PositiveSmallIntegerField(default=1)
    bill_name = models.CharField(max_length=200, blank=True)
    bill_email = models.EmailField(blank=True)
    starts_on = models.DateField(null=True, blank=True, help_text="First month billed. Blank: now.")
    paused = models.BooleanField(default=False)
    note = models.CharField(max_length=300, blank=True)
    stripe_customer_id = models.CharField(max_length=80, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def payer_name(self):
        return self.bill_name or self.client.name

    def __str__(self):
        return f"{self.client} billing"


class Invoice(models.Model):
    DRAFT, OPEN, PAID, FAILED, VOID = "draft", "open", "paid", "failed", "void"
    STATUSES = [(DRAFT, "Draft in Stripe"), (OPEN, "Sent"), (PAID, "Paid"), (FAILED, "Payment failed"), (VOID, "Voided")]
    month = models.DateField()
    client = models.ForeignKey(Client, on_delete=models.SET_NULL, null=True, blank=True, related_name="invoices")
    agency = models.ForeignKey(Agency, on_delete=models.SET_NULL, null=True, blank=True, related_name="invoices")
    payer_name = models.CharField(max_length=200)
    payer_email = models.EmailField(blank=True)
    lines = models.JSONField(default=list)  # [{"description": str, "cents": int}]
    total_cents = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT)
    stripe_invoice_id = models.CharField(max_length=80, blank=True, db_index=True)
    lines_added = models.PositiveSmallIntegerField(default=0)  # how many lines made it into Stripe (safe retries)
    number = models.CharField(max_length=80, blank=True)
    hosted_url = models.URLField(max_length=500, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_by = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["-month", "payer_name"]
        constraints = [
            models.UniqueConstraint(fields=["month", "client"], condition=models.Q(client__isnull=False),
                                    name="one_invoice_per_client_month"),
            models.UniqueConstraint(fields=["month", "agency"], condition=models.Q(agency__isnull=False),
                                    name="one_invoice_per_agency_month"),
        ]

    def __str__(self):
        return f"{self.payer_name} {self.month:%b %Y}"

    @property
    def payer_key(self):
        return f"a{self.agency_id}" if self.agency_id else f"c{self.client_id}"


class StripeEvent(models.Model):
    """Webhook events already handled, so a retried event is never applied twice."""
    event_id = models.CharField(max_length=80, unique=True)
    type = models.CharField(max_length=80)
    received_at = models.DateTimeField(auto_now_add=True)
