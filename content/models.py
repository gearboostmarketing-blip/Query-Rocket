"""Copy Rocket: the content calendar. What each client gets (their plan's commitments) becomes dated slots;
each slot is written (AI draft from a template, a person edits), approved, and published or handed on."""
from django.db import models

from core.models import Client


class Item(models.Model):
    BLOG, PAGE, GBP, SOCIAL, EMAIL, MAGNET, VIDEO, OTHER = "blog", "page", "gbp", "social", "email", "magnet", "video", "other"
    KINDS = [(BLOG, "Blog post"), (PAGE, "Website page"), (GBP, "Google Business Profile post"), (SOCIAL, "Social post"),
             (EMAIL, "Email"), (MAGNET, "Lead magnet"), (VIDEO, "Video"), (OTHER, "Other")]
    IDEA, DRAFT, REVIEW, APPROVED, DONE = "idea", "draft", "review", "approved", "done"
    STATUSES = [(IDEA, "To write"), (DRAFT, "Drafting"), (REVIEW, "Ready for review"), (APPROVED, "Approved"), (DONE, "Published")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="content_items")
    kind = models.CharField(max_length=10, choices=KINDS, default=BLOG)
    platform = models.CharField(max_length=20, blank=True)       # facebook, instagram, linkedin (social posts)
    title = models.CharField(max_length=300, blank=True)
    brief = models.TextField(blank=True)                         # what it's about, for whom, the angle
    template = models.CharField(max_length=40, blank=True)       # a key in templates.TEMPLATES
    body = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=IDEA, db_index=True)
    due = models.DateField(db_index=True)
    assignee = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="content_items")
    commitment = models.CharField(max_length=20, blank=True)     # the plan commitment this slot fulfils
    slot = models.CharField(max_length=20, blank=True)           # which occurrence (date) of that commitment
    published_url = models.URLField(max_length=1000, blank=True)
    wp_post_id = models.PositiveIntegerField(null=True, blank=True)
    pdf_token = models.CharField(max_length=40, blank=True)      # lead magnets: the public download link's key
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["due", "id"]
        constraints = [models.UniqueConstraint(fields=["client", "commitment", "slot"], condition=~models.Q(commitment=""),
                                               name="one_item_per_commitment_slot")]

    def __str__(self):
        return self.title or f"{self.get_kind_display()} for {self.client}"

    @property
    def is_done(self):
        return self.status in (self.APPROVED, self.DONE)


class Meeting(models.Model):
    """A recurring client meeting (planning, check-in) that should show on the calendar and in reminders."""
    WEEKLY, BIWEEKLY, MONTHLY, QUARTERLY = "weekly", "biweekly", "monthly", "quarterly"
    REPEATS = [(WEEKLY, "Every week"), (BIWEEKLY, "Every 2 weeks"), (MONTHLY, "Every month"), (QUARTERLY, "Every 3 months")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="meetings")
    title = models.CharField(max_length=200, default="Content planning")
    first = models.DateTimeField()
    repeat = models.CharField(max_length=10, choices=REPEATS, default=MONTHLY)
    attendees = models.ManyToManyField("auth.User", blank=True, related_name="client_meetings")
    notes = models.TextField(blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["first"]
