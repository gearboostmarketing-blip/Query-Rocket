"""AIEO (getting named and cited by AI answers) and agent readiness (can an AI agent use the site?).

Both live in the SEO area, on the client's main site, next to AI visibility.
"""
from django.db import models

from core.models import Client, Site


class Action(models.Model):
    """Something to do so AI engines name the business: get onto a source they trust, fix a wrong fact, answer a
    question on the site, claim a listing. Made from AI visibility scans; a person decides what to act on."""
    CITATION, FACT, PAGE, LISTING, ACCESS = "citation", "fact", "page", "listing", "access"
    KINDS = [(CITATION, "Get onto a source AI trusts"), (FACT, "Fix a wrong fact"), (PAGE, "Answer a question on the site"),
             (LISTING, "Claim a listing"), (ACCESS, "Let AI in")]
    OPEN, PLANNED, DONE, DISMISSED = "open", "planned", "done", "dismissed"
    STATUSES = [(OPEN, "To decide"), (PLANNED, "On the checklist"), (DONE, "Done"), (DISMISSED, "Not for us")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="aieo_actions")
    kind = models.CharField(max_length=12, choices=KINDS)
    key = models.CharField(max_length=300)          # what makes it the same action next scan (domain, fact, question)
    title = models.CharField(max_length=300)
    detail = models.TextField(blank=True)
    weight = models.PositiveSmallIntegerField(default=1)  # how often the scans pointed at it
    status = models.CharField(max_length=10, choices=STATUSES, default=OPEN)
    checklist_entry = models.ForeignKey("core.ChecklistEntry", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["status", "-weight", "-created_at"]
        constraints = [models.UniqueConstraint(fields=["client", "kind", "key"], name="one_aieo_action_per_key")]


class ReadinessCheck(models.Model):
    """Can an AI agent read and use this site? Checked on the key pages after a person asks."""
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="readiness_checks")
    ran_at = models.DateTimeField(auto_now_add=True)
    score = models.PositiveSmallIntegerField(default=0)
    results = models.JSONField(default=list)  # [{"key", "label", "ok", "detail", "fix"}]
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-ran_at"]


class AgentTask(models.Model):
    """A job a customer's AI agent might try on the site, e.g. 'Request a quote for a 12x16 deck'."""
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="agent_tasks")
    goal = models.CharField(max_length=300)
    success_hint = models.CharField(max_length=300, blank=True)  # what "done" looks like, e.g. "the quote form is filled in"
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class AgentRun(models.Model):
    QUEUED, RUNNING, PASSED, FAILED, ERROR = "queued", "running", "passed", "failed", "error"
    task = models.ForeignKey(AgentTask, on_delete=models.CASCADE, related_name="runs")
    status = models.CharField(max_length=10, default=QUEUED)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    steps = models.JSONField(default=list)  # [{"do": "click", "target": "Get a quote", "ok": true, "note": "..."}]
    summary = models.TextField(blank=True)   # where it got stuck, in plain words
    blocked_submit = models.BooleanField(default=False)  # it reached a real submit; we stopped it from sending

    class Meta:
        ordering = ["-started_at"]
