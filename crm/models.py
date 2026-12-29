"""Leads: the client's leads, built on Data Rocket's people.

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
    NOTE, CALL_OUT, TEXT, EMAIL, STAGE, CALL_IN, MISSED, FORM, ORDER, TASK, CHAT, BOOKED = (
        "note", "call_out", "text", "email", "stage", "call_in", "missed", "form", "order", "task", "chat", "booked")
    KINDS = [(NOTE, "Note"), (CALL_OUT, "Called them"), (TEXT, "Texted"), (EMAIL, "Emailed"), (STAGE, "Stage changed"),
             (CALL_IN, "They called"), (MISSED, "Missed call"), (FORM, "Sent a form"), (ORDER, "Ordered"), (TASK, "Task done"),
             (CHAT, "Chat"), (BOOKED, "Booking")]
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


# ------------------------------------------------------------------ on the client's website: forms, chat, booking

def _key():
    import secrets
    return secrets.token_urlsafe(16)


class SiteWidget(models.Model):
    """One script on the client's website draws their forms, chat bubble and booking calendar.
    The key is public (it's in the page); it only allows what a visitor could do anyway."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="widget")
    key = models.CharField(max_length=32, unique=True, default=_key)
    color = models.CharField(max_length=7, default="#0f8a8a")
    chat_on = models.BooleanField(default=False)
    chat_title = models.CharField(max_length=80, default="Questions? We're here.")
    chat_greeting = models.CharField(max_length=300, default="Hi! How can we help today?")
    chat_away = models.CharField(max_length=300, default="We're away right now. Leave your number or email and we'll get back to you first thing.")
    chat_ask_after = models.PositiveSmallIntegerField(default=2)   # minutes without a reply before asking how to reach them
    chat_hours = models.JSONField(default=dict, blank=True)        # {"mon": [["08:00", "17:00"]], ...}; empty = always staffed
    chat_position = models.CharField(max_length=5, default="right")
    updated_at = models.DateTimeField(auto_now=True)


class Form(models.Model):
    FIELD_TYPES = [("text", "Short text"), ("email", "Email"), ("phone", "Phone"), ("textarea", "Long text"),
                   ("select", "Dropdown"), ("radio", "Choose one"), ("checkbox", "Checkboxes"), ("date", "Date"),
                   ("number", "Number"), ("address", "Address"), ("heading", "Heading or note")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="lead_forms")
    key = models.CharField(max_length=32, unique=True, default=_key)
    name = models.CharField(max_length=120)
    fields = models.JSONField(default=list, blank=True)   # see crm/forms_.py clean_fields
    submit_label = models.CharField(max_length=60, default="Send")
    success_message = models.CharField(max_length=500, default="Thanks! We got your message and will be in touch shortly.")
    redirect_url = models.URLField(blank=True)
    optin_label = models.CharField(max_length=200, blank=True)   # shown as an unticked box; ticked = joins the email list
    optin_tag = models.CharField(max_length=60, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]


class FormEntry(models.Model):
    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name="entries")
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="form_entries")
    lead = models.ForeignKey(Lead, on_delete=models.SET_NULL, null=True, blank=True, related_name="form_entries")
    data = models.JSONField(default=list)                  # [[label, value], ...] in form order
    page = models.CharField(max_length=500, blank=True)
    spam = models.BooleanField(default=False)
    at = models.DateTimeField()

    class Meta:
        ordering = ["-at"]


class ChatThread(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="chats")
    token = models.CharField(max_length=48, unique=True)       # the visitor's secret for this conversation
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="chats")
    lead = models.ForeignKey(Lead, on_delete=models.SET_NULL, null=True, blank=True, related_name="chats")
    vid = models.CharField(max_length=48, blank=True)
    page = models.CharField(max_length=500, blank=True)
    name = models.CharField(max_length=120, blank=True)
    started_at = models.DateTimeField()
    last_at = models.DateTimeField()
    visitor_seen_at = models.DateTimeField(null=True, blank=True)   # last time the visitor's page checked in
    staff_read_at = models.DateTimeField(null=True, blank=True)
    asked_contact = models.BooleanField(default=False)
    closed = models.BooleanField(default=False)

    class Meta:
        ordering = ["-last_at"]

    @property
    def unread(self):
        last = self.messages.filter(who=ChatMessage.VISITOR).order_by("-at").first()
        return bool(last and (not self.staff_read_at or last.at > self.staff_read_at))

    @property
    def visitor_here(self):
        from django.utils import timezone
        from datetime import timedelta
        return bool(self.visitor_seen_at and self.visitor_seen_at > timezone.now() - timedelta(seconds=45))


class ChatMessage(models.Model):
    VISITOR, STAFF, AUTO = "visitor", "staff", "auto"
    thread = models.ForeignKey(ChatThread, on_delete=models.CASCADE, related_name="messages")
    who = models.CharField(max_length=8)
    by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    body = models.TextField()
    at = models.DateTimeField()

    class Meta:
        ordering = ["at", "id"]


class BookingSettings(models.Model):
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="booking")
    on = models.BooleanField(default=False)
    title = models.CharField(max_length=120, default="Book a time")
    intro = models.CharField(max_length=500, blank=True)
    tz = models.CharField(max_length=40, default="America/New_York")
    hours = models.JSONField(default=dict, blank=True)          # {"mon": [["08:00", "17:00"]], ...}
    min_notice_hours = models.PositiveSmallIntegerField(default=4)
    days_ahead = models.PositiveSmallIntegerField(default=30)
    buffer_minutes = models.PositiveSmallIntegerField(default=15)
    step_minutes = models.PositiveSmallIntegerField(default=30)
    per_slot = models.PositiveSmallIntegerField(default=1)      # how many bookings can share a time (crews)
    ask_address = models.BooleanField(default=False)
    remind_hours = models.PositiveSmallIntegerField(default=24)  # 0 = no reminder
    confirm_text = models.BooleanField(default=True)
    feed_token = models.CharField(max_length=32, default=_key)   # private calendar feed for Google/Apple Calendar
    updated_at = models.DateTimeField(auto_now=True)


class Service(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="services")
    name = models.CharField(max_length=120)
    minutes = models.PositiveSmallIntegerField(default=60)
    description = models.CharField(max_length=300, blank=True)
    price_note = models.CharField(max_length=60, blank=True)
    active = models.BooleanField(default=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]


class Appointment(models.Model):
    BOOKED, DONE, CANCELLED, NO_SHOW = "booked", "done", "cancelled", "no_show"
    STATUSES = [(BOOKED, "Booked"), (DONE, "Done"), (CANCELLED, "Cancelled"), (NO_SHOW, "No-show")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="appointments")
    service = models.ForeignKey(Service, on_delete=models.SET_NULL, null=True, blank=True, related_name="appointments")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="appointments")
    lead = models.ForeignKey(Lead, on_delete=models.SET_NULL, null=True, blank=True, related_name="appointments")
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=10, choices=STATUSES, default=BOOKED)
    notes = models.TextField(blank=True)
    address = models.CharField(max_length=300, blank=True)
    token = models.CharField(max_length=32, unique=True, default=_key)
    reminded_at = models.DateTimeField(null=True, blank=True)
    booked_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["starts_at"]


class TimeOff(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="time_off")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["starts_at"]


# ------------------------------------------------------------------ automatic follow-ups

class Workflow(models.Model):
    """When something happens to a lead, do these steps: wait, text, email, make a task, move the stage.
    Off until someone turns it on. Stops when the person replies, the lead is won or lost, or they opt out."""
    TRIGGERS = [("new_lead", "A new lead comes in"), ("form", "Someone sends a form"), ("chat", "Someone starts a chat"),
                ("missed_call", "A call is missed"), ("booked", "Someone books a time"), ("stage", "A lead moves to a stage"),
                ("emailed", "Someone emails the business"), ("texted", "Someone texts the business")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="workflows")
    name = models.CharField(max_length=120)
    trigger = models.CharField(max_length=12, choices=TRIGGERS, default="new_lead")
    trigger_value = models.CharField(max_length=60, blank=True)   # a stage, a form key, or a lead source (form/call/chat...)
    steps = models.JSONField(default=list, blank=True)            # see crm/automation.py STEP_TYPES
    stop_on_reply = models.BooleanField(default=True)
    quiet_hours = models.BooleanField(default=True)               # texts only 8am–8pm the client's time
    once_per_person_days = models.PositiveSmallIntegerField(default=0)  # 0 = every time; e.g. 1 for email auto-replies
    on = models.BooleanField(default=False)
    turned_on_by = models.CharField(max_length=150, blank=True)
    turned_on_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]


class WorkflowRun(models.Model):
    ACTIVE, DONE, STOPPED = "active", "done", "stopped"
    workflow = models.ForeignKey(Workflow, on_delete=models.CASCADE, related_name="runs")
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, null=True, blank=True, related_name="workflow_runs")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="workflow_runs")
    step = models.PositiveSmallIntegerField(default=0)
    next_at = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=8, default=ACTIVE, db_index=True)
    stopped_reason = models.CharField(max_length=120, blank=True)
    history = models.JSONField(default=list, blank=True)          # [[iso time, what happened], ...]
    started_at = models.DateTimeField()
    appointment = models.ForeignKey(Appointment, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-started_at"]


# ------------------------------------------------------------------ contact book

class ContactTag(models.Model):
    """A word your team put on a person, like "Repeat buyer"."""
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="contact_tags")
    name = models.CharField(max_length=40)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["person", "name"], name="one_tag_per_person")]


class ContactExport(models.Model):
    """Who took a list of people out of Query Rocket, when, and how many."""
    by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, related_name="+")
    client = models.ForeignKey(Client, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    what = models.CharField(max_length=20)  # spreadsheet, emails
    people = models.PositiveIntegerField()
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]
