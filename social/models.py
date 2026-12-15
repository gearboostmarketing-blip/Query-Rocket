"""Post Rocket: approved calendar posts go out to the client's Google profile, Facebook page, Instagram and LinkedIn."""
from django.db import models

from core.models import Client


class Account(models.Model):
    PLATFORMS = [("facebook", "Facebook page"), ("instagram", "Instagram"), ("linkedin", "LinkedIn"), ("gbp", "Google Business Profile")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="social_accounts")
    platform = models.CharField(max_length=12, choices=PLATFORMS)
    external_id = models.CharField(max_length=120)   # page id, Instagram user id, urn:li:organization:… or urn:li:person:…
    name = models.CharField(max_length=200)
    token_enc = models.TextField(blank=True)          # not used for gbp (the Google sign-in is)
    expires_at = models.DateTimeField(null=True, blank=True)
    connected_by = models.CharField(max_length=150, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "platform", "external_id"], name="one_social_account")]

    def __str__(self):
        return f"{self.get_platform_display()}: {self.name}"


class Publication(models.Model):
    QUEUED, PUBLISHED, FAILED = "queued", "published", "failed"
    item = models.ForeignKey("content.Item", on_delete=models.CASCADE, related_name="publications")
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="publications")
    scheduled_at = models.DateTimeField()
    image_url = models.URLField(max_length=1000, blank=True)
    link_url = models.URLField(max_length=1000, blank=True)
    status = models.CharField(max_length=10, default=QUEUED)
    external_id = models.CharField(max_length=200, blank=True)
    url = models.URLField(max_length=1000, blank=True)
    error = models.TextField(blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    published_at = models.DateTimeField(null=True, blank=True)
    queued_by = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["scheduled_at"]
        constraints = [models.UniqueConstraint(fields=["item", "account"], name="one_publication_per_account")]
