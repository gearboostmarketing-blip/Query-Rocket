"""Lead Rocket: the client's leads, built on Data Rocket's people.

A Lead is one opportunity (a quote, a job, an order inquiry) for a person. It moves through stages, carries a value,
and remembers where the person first came from, so won revenue can be traced back to the marketing that earned it.
Leads create themselves from forms, calls and orders; nobody types them in (they can, though).
"""
from django.db import models

from core.models import Client, Site
from data.models import Person


class Lead(models.Model):
    NEW, CONTACTED, QUOTED, WON, LOST = "new", "contacted", "quoted", "won", "lost"
    STAGES = [(NEW, "New"), (CONTACTED, "Contacted"), (QUOTED, "Quoted"), (WON, "Won"), (LOST, "Lost")]
    OPEN = (NEW, CONTACTED, QUOTED)
    LOST_REASONS = [("price", "Price"), ("no_answer", "Never reached them"), ("elsewhere", "Went elsewhere"),
                    ("not_fit", "Not a fit"), ("spam", "Spam or wrong number"), ("other", "Other")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="leads")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="leads")
    title = models.CharField(max_length=200, blank=True)
    stage = models.CharField(max_length=12, choices=STAGES, default=NEW, db_index=True)
    value_cents = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=80, blank=True)   # where the person first came from
    medium = models.CharField(max_length=40, blank=True)
    came_by = models.CharField(max_length=20, blank=True)  # form, call, order, manual
    summary = models.TextField(blank=True)                 # what they asked for, in their words where possible
    lost_reason = models.CharField(max_length=20, choices=LOST_REASONS, blank=True)
    owner = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="leads")
    created_at = models.DateTimeField()
    first_response_at = models.DateTimeField(null=True, blank=True)
    next_step = models.CharField(max_length=200, blank=True)
    next_step_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    alerted_at = models.DateTimeField(null=True, blank=True)   # when the new-lead alert went out (once)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["client", "stage", "created_at"])]

    def __str__(self):
        return self.title or str(self.person)

    @property
    def is_open(self):
        return self.stage in self.OPEN

    @property
    def response_minutes(self):
        if not self.first_response_at:
            return None
        return max(0, int((self.first_response_at - self.created_at).total_seconds() // 60))


class Activity(models.Model):
    NOTE, CALL_OUT, TEXT, EMAIL, STAGE, CALL_IN, MISSED, FORM, ORDER, TASK = (
        "note", "call_out", "text", "email", "stage", "call_in", "missed", "form", "order", "task")
    KINDS = [(NOTE, "Note"), (CALL_OUT, "Called them"), (TEXT, "Texted"), (EMAIL, "Emailed"), (STAGE, "Stage changed"),
             (CALL_IN, "They called"), (MISSED, "Missed call"), (FORM, "Sent a form"), (ORDER, "Ordered"), (TASK, "Task done")]
    RESPONSES = (CALL_OUT, TEXT, EMAIL)  # count as answering a new lead
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="crm_activity")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="crm_activity")
    lead = models.ForeignKey(Lead, on_delete=models.SET_NULL, null=True, blank=True, related_name="activity")
    kind = models.CharField(max_length=12, choices=KINDS)
    body = models.TextField(blank=True)
    by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    at = models.DateTimeField()

    class Meta:
        ordering = ["-at"]


class Task(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="crm_tasks")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, null=True, blank=True, related_name="crm_tasks")
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, null=True, blank=True, related_name="tasks")
    title = models.CharField(max_length=200)
    due_at = models.DateTimeField()
    assignee = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="crm_tasks")
    done_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["due_at"]


# ------------------------------------------------------------------ calls (Twilio)

class PhoneSettings(models.Model):
    """A client's call tracking: where calls ring, and what callers hear."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="phone")
    forward_to = models.CharField(max_length=20, blank=True)     # the business's real number, E.164
    record = models.BooleanField(default=True)
    greeting = models.CharField(max_length=300, default="This call may be recorded for quality.")
    ring_seconds = models.PositiveSmallIntegerField(default=20)
    text_back = models.BooleanField(default=False)                # text a missed caller (needs A2P 10DLC registration)
    text_back_message = models.CharField(max_length=300, default="Sorry we missed your call! How can we help? Reply here and we'll get right back to you.")
    texting_registered = models.BooleanField(default=False)       # A2P 10DLC brand and campaign approved for this client
    swap_on_site = models.BooleanField(default=True)              # show the right tracking number to each visitor
    business_number = models.CharField(max_length=20, blank=True) # the number printed on the site, to swap out


class TrackingNumber(models.Model):
    """A Twilio number that forwards to the client and says where the caller found it."""
    SOURCES = [("organic", "Search"), ("ai", "AI answers"), ("cpc", "Paid search"), ("social", "Social"), ("email", "Email"),
               ("referral", "Other sites"), ("direct", "Direct and everything else"), ("gbp", "Google Business Profile"),
               ("print", "Print, signs and vehicles"), ("other", "Other")]
    WEB = ("organic", "ai", "cpc", "social", "email", "referral", "direct")  # swapped on the website
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="tracking_numbers")
    number = models.CharField(max_length=20, unique=True)  # E.164
    twilio_sid = models.CharField(max_length=40, blank=True)
    source = models.CharField(max_length=12, choices=SOURCES)
    label = models.CharField(max_length=80, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["source", "id"]


class Call(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="calls")
    tracking = models.ForeignKey(TrackingNumber, on_delete=models.SET_NULL, null=True, related_name="calls")
    call_sid = models.CharField(max_length=40, unique=True)
    caller = models.CharField(max_length=20, blank=True)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="calls")
    lead = models.ForeignKey(Lead, on_delete=models.SET_NULL, null=True, blank=True, related_name="calls")
    started_at = models.DateTimeField()
    status = models.CharField(max_length=20, blank=True)  # answered, missed, busy, failed
    seconds = models.PositiveIntegerField(default=0)
    recording_sid = models.CharField(max_length=40, blank=True)
    recording_seconds = models.PositiveIntegerField(default=0)
    texted_back_at = models.DateTimeField(null=True, blank=True)
    first_time = models.BooleanField(default=False)

    class Meta:
        ordering = ["-started_at"]

    @property
    def missed(self):
        return self.status in ("missed", "busy", "failed")


class AlertSettings(models.Model):
    """Who hears about a new lead the moment it arrives, and how."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="lead_alerts")
    emails = models.JSONField(default=list, blank=True)       # addresses to email
    texts = models.JSONField(default=list, blank=True)        # phone numbers to text (needs registered texting)
    portal_users = models.BooleanField(default=True)          # also email everyone with client access
    calls_too = models.BooleanField(default=False)            # missed calls count as new leads for alerts
    updated_at = models.DateTimeField(auto_now=True)


class SavedReply(models.Model):
    """A reply someone uses again and again ("Thanks for reaching out…"). {first_name} and {business} fill in."""
    client = models.ForeignKey(Client, on_delete=models.CASCADE, null=True, blank=True, related_name="saved_replies")
    title = models.CharField(max_length=80)
    body = models.TextField()
    created_by = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["title"]
