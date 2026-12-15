"""Local Rocket: the client's Google Business Profile: its numbers, its reviews, and asking happy customers for one."""
from django.db import models

from core.models import Client, GoogleAccount


class GbpLink(models.Model):
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="gbp")
    account = models.ForeignKey(GoogleAccount, on_delete=models.SET_NULL, null=True, related_name="+")
    account_name = models.CharField(max_length=80, blank=True)   # accounts/123
    location_name = models.CharField(max_length=80, blank=True)  # locations/456
    title = models.CharField(max_length=300, blank=True)
    review_link = models.URLField(max_length=500, blank=True)    # where customers write a review
    synced_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)
    rating = models.FloatField(null=True, blank=True)
    review_count = models.PositiveIntegerField(null=True, blank=True)


class GbpDaily(models.Model):
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="gbp_daily")
    date = models.DateField()
    views = models.PositiveIntegerField(default=0)        # impressions on Maps and Search, desktop and mobile
    calls = models.PositiveIntegerField(default=0)
    directions = models.PositiveIntegerField(default=0)
    website = models.PositiveIntegerField(default=0)
    messages = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "date"], name="one_gbp_day")]


class Review(models.Model):
    STARS = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5}
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="reviews")
    review_id = models.CharField(max_length=200)
    author = models.CharField(max_length=200, blank=True)
    rating = models.PositiveSmallIntegerField(default=0)
    text = models.TextField(blank=True)
    created_at = models.DateTimeField()
    reply = models.TextField(blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
    replied_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    draft = models.TextField(blank=True)   # AI-suggested reply, never posted until a person sends it
    seen_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["client", "review_id"], name="one_review_per_id")]

    @property
    def needs_reply(self):
        return not self.reply


class ReviewRequest(models.Model):
    """A customer asked for a review (by email or text), so nobody is asked twice by accident."""
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="review_requests")
    person = models.ForeignKey("data.Person", on_delete=models.CASCADE, related_name="review_requests")
    channel = models.CharField(max_length=10)  # email, text
    sent_at = models.DateTimeField(auto_now_add=True)
    sent_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
