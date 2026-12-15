"""Success Rocket: how each client is doing, what they've been told, and what they've asked for."""
from datetime import timedelta

from django.db import models
from django.utils import timezone

from core.models import ChecklistEntry, Client


class Care(models.Model):
    """Who looks after a client and how often we check in."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="care")
    manager = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="cared_clients")
    checkin_days = models.PositiveSmallIntegerField(default=30)
    goals = models.TextField(blank=True)   # what the client wants out of this, in their words
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Care for {self.client}"


class Touchpoint(models.Model):
    CALL, MEETING, EMAIL, TEXT, VISIT, NOTE = "call", "meeting", "email", "text", "visit", "note"
    KINDS = [(CALL, "Call"), (MEETING, "Meeting"), (EMAIL, "Email"), (TEXT, "Text"), (VISIT, "Visit"), (NOTE, "Note")]
    GOOD, OKAY, WORRIED = "good", "okay", "worried"
    MOODS = [(GOOD, "Happy"), (OKAY, "Okay"), (WORRIED, "Worried")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="touchpoints")
    kind = models.CharField(max_length=10, choices=KINDS, default=CALL)
    mood = models.CharField(max_length=10, choices=MOODS, default=OKAY)
    summary = models.TextField()
    next_step = models.CharField(max_length=200, blank=True)
    next_at = models.DateField(null=True, blank=True)
    happened_at = models.DateTimeField(default=timezone.now)
    by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["-happened_at", "-id"]

    @property
    def counts_as_contact(self):
        return self.kind != self.NOTE


class Request(models.Model):
    """Something the client asked for. Routed to an area, and onto that area's checklist so it gets done."""
    NEW, DOING, DONE, DECLINED = "new", "doing", "done", "declined"
    STATUSES = [(NEW, "New"), (DOING, "In progress"), (DONE, "Done"), (DECLINED, "Not doing")]
    OPEN = (NEW, DOING)
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="requests")
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True)
    area = models.CharField(max_length=12, default="seo")
    status = models.CharField(max_length=10, choices=STATUSES, default=NEW, db_index=True)
    due = models.DateField(null=True, blank=True)
    assignee = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="client_requests")
    entry = models.ForeignKey(ChecklistEntry, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    note = models.CharField(max_length=300, blank=True)    # what we told them (why not, or what was done)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.CharField(max_length=150, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def is_open(self):
        return self.status in self.OPEN

    @property
    def overdue(self):
        return self.overdue_on(timezone.localdate())

    def overdue_on(self, day):
        """Past its date, or open two weeks with no date."""
        if not self.is_open:
            return False
        if self.due:
            return self.due < day
        return timezone.localtime(self.created_at).date() < day - timedelta(days=14)


class Snapshot(models.Model):
    """A frozen, shareable 'here's where we are' page for the client. No login; read-only; expires."""
    DAYS = 90
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="snapshots")
    month = models.DateField()
    token_hash = models.CharField(max_length=64, unique=True)
    token_enc = models.TextField()
    note = models.TextField(blank=True)
    data = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.CharField(max_length=150, blank=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    views = models.PositiveIntegerField(default=0)
    last_viewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def live(self):
        return not self.revoked_at and self.expires_at > timezone.now()
