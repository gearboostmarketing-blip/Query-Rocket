from datetime import timedelta
from urllib.parse import urlparse

from django.db import models
from django.utils import timezone

from .areas import default_client_areas, default_live


class Agency(models.Model):
    """Who the work is for: GearBoost's own clients, or a partner agency's (white label). Clients sit under one."""
    name = models.CharField(max_length=200, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "agencies"

    def __str__(self):
        return self.name


class Client(models.Model):
    """A business with one or more sites (for example a main site and a separate shop on a subdomain).
    Each site is crawled, fixed and connected to WordPress on its own. The client is what the business sees:
    one SEO plan, one monthly checklist and one monthly report covering all its sites, kept on its main site."""
    name = models.CharField(max_length=200, unique=True)
    agency = models.ForeignKey(Agency, on_delete=models.SET_NULL, null=True, blank=True, related_name="clients")
    # Holds the client's checklist, report, report emails, map pack and AI visibility. Defaults to the first site added.
    main_site = models.ForeignKey("Site", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # Which areas of the platform the client's plan includes (see areas.py). SEO is always on.
    areas = models.JSONField(default=default_client_areas, blank=True)
    # GearBoost itself: its leads are our own sales, kept apart from clients' leads.
    is_us = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def main(self):
        sites = list(self.sites.all())
        if self.main_site_id and any(s.id == self.main_site_id for s in sites):
            return next(s for s in sites if s.id == self.main_site_id)
        return min(sites, key=lambda s: s.id) if sites else None

    @classmethod
    def unique_name(cls, name, exclude_id=None):
        """`name`, or `name (2)`, `name (3)`... if another client already has it."""
        base = " ".join((name or "Client").split())[:190] or "Client"
        out, n = base, 2
        while cls.objects.filter(name=out).exclude(id=exclude_id).exists():
            out, n = f"{base} ({n})", n + 1
        return out


class Site(models.Model):
    name = models.CharField(max_length=200)
    client = models.ForeignKey(Client, on_delete=models.SET_NULL, null=True, blank=True, related_name="sites",
                               help_text="Sites of the same client can be viewed together in Results.")
    url = models.URLField(help_text="Homepage URL, e.g. https://example.com/")
    max_pages = models.PositiveIntegerField(default=500)
    # How pages are fetched. "auto" uses the WordPress plugin whenever it's connected and new enough.
    CRAWL_AUTO, CRAWL_PLUGIN, CRAWL_DIRECT = "auto", "plugin", "direct"
    CRAWL_CHOICES = [
        (CRAWL_AUTO, "Through the plugin when connected"),
        (CRAWL_PLUGIN, "Always through the plugin"),
        (CRAWL_DIRECT, "Directly from Query Rocket"),
    ]
    crawl_via = models.CharField(max_length=10, choices=CRAWL_CHOICES, default=CRAWL_AUTO)
    # The client's SEO plan: decides which monthly checklist tasks GearBoost does for them.
    seo_tier = models.CharField(max_length=12, default="essentials",
                                choices=[("essentials", "Essentials"), ("growth", "Growth"), ("authority", "Authority")])
    # robots.txt, llms.txt, HTTPS and AI-crawler rules, read after each crawl (see site_tech.py).
    tech = models.JSONField(default=dict, blank=True)
    # Who gets the monthly report, comma separated.
    report_emails = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_crawled_at = models.DateTimeField(null=True, blank=True)

    # What Query Rocket understood about the business. Filled by the AI, confirmed by a human.
    profile = models.JSONField(default=dict, blank=True)
    profile_updated_at = models.DateTimeField(null=True, blank=True)
    profile_confirmed = models.BooleanField(default=False)

    # Google Business listing (found through Google Places) and the map pack grid around it.
    place_id = models.CharField(max_length=300, blank=True)
    place_name = models.CharField(max_length=300, blank=True)
    place_address = models.CharField(max_length=500, blank=True)
    place_lat = models.FloatField(null=True, blank=True)
    place_lng = models.FloatField(null=True, blank=True)
    place_rating = models.FloatField(null=True, blank=True)
    place_reviews = models.PositiveIntegerField(null=True, blank=True)
    place_checked_at = models.DateTimeField(null=True, blank=True)
    map_grid_size = models.PositiveSmallIntegerField(default=7)       # 5, 7, or 9 dots per side
    map_spacing_miles = models.FloatField(default=1.0)                 # distance between dots

    # Last fix-writing run, and the last AI problem (low credit, bad key, missing model), shown on the Fixes page.
    fixes_run_at = models.DateTimeField(null=True, blank=True)
    fixes_run_summary = models.CharField(max_length=300, blank=True)
    ai_error = models.TextField(blank=True)
    ai_error_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def domain(self):
        return urlparse(self.url).netloc.lower().removeprefix("www.")

    @property
    def client_sites(self):
        """This site and the other sites of the same client (just this site when it has no client)."""
        return list(self.client.sites.order_by("id")) if self.client_id else [self]

    @property
    def client_main(self):
        """The site that holds the client's checklist and report (this site when it's the client's only site)."""
        main = self.client.main if self.client_id else None
        return main or self

    @property
    def is_client_main(self):
        return self.client_main.id == self.id

    @property
    def multi_site(self):
        return bool(self.client_id) and self.client.sites.count() > 1

    @property
    def active_crawl(self):
        run = self.crawls.filter(status__in=[CrawlRun.QUEUED, CrawlRun.RUNNING]).first()
        return None if run and run.is_stuck else run

    @property
    def latest_crawl(self):
        return self.crawls.order_by("-started_at").first()


class CrawlRun(models.Model):
    QUEUED, RUNNING, DONE, FAILED = "queued", "running", "done", "failed"
    STATUS_CHOICES = [(QUEUED, "Queued"), (RUNNING, "Running"), (DONE, "Done"), (FAILED, "Failed")]

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="crawls")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=QUEUED)
    stage = models.CharField(max_length=60, blank=True)
    pages_crawled = models.PositiveIntegerField(default=0)
    issues_found = models.PositiveIntegerField(default=0)
    ai_used = models.BooleanField(default=False)
    via = models.CharField(max_length=10, blank=True)  # "plugin" or "direct": how this crawl fetched pages
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]

    STUCK_RUNNING = timedelta(minutes=45)
    STUCK_QUEUED = timedelta(hours=6)

    @property
    def is_stuck(self):
        """No sign of life: the worker was restarted or killed. Must never block the next crawl."""
        seen = self.heartbeat_at or self.started_at
        if self.status == self.RUNNING:
            return timezone.now() - seen > self.STUCK_RUNNING
        return self.status == self.QUEUED and timezone.now() - seen > self.STUCK_QUEUED

    def set_stage(self, stage, **fields):
        self.stage = stage
        fields["heartbeat_at"] = timezone.now()
        for k, v in fields.items():
            setattr(self, k, v)
        self.save(update_fields=["stage", *fields.keys()])

    @property
    def duration(self):
        if self.finished_at:
            return self.finished_at - self.started_at
        return None


class Page(models.Model):
    PAGE_TYPES = [
        ("home", "Homepage"),
        ("service", "Service"),
        ("location", "Location"),
        ("service_location", "Service + location"),
        ("product", "Product"),
        ("product_category", "Product category"),
        ("blog_post", "Blog post"),
        ("blog_index", "Blog index"),
        ("about", "About"),
        ("contact", "Contact"),
        ("faq", "FAQ"),
        ("gallery", "Gallery / portfolio"),
        ("legal", "Legal / policy"),
        ("utility", "Utility"),
        ("other", "Other"),
    ]
    INTENTS = [
        ("local", "Local"),
        ("transactional", "Transactional"),
        ("commercial", "Commercial"),
        ("informational", "Informational"),
        ("navigational", "Navigational"),
    ]

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="pages")
    url = models.URLField(max_length=1000)
    status_code = models.PositiveIntegerField(null=True, blank=True)
    redirect_to = models.URLField(max_length=1000, blank=True)
    in_sitemap = models.BooleanField(default=False)
    blocked_by_robots = models.BooleanField(default=False)
    response_ms = models.PositiveIntegerField(null=True, blank=True)

    title = models.TextField(blank=True)
    meta_description = models.TextField(blank=True)
    meta_robots = models.CharField(max_length=200, blank=True)
    canonical = models.URLField(max_length=1000, blank=True)
    h1s = models.JSONField(default=list, blank=True)
    headings = models.JSONField(default=list, blank=True)
    word_count = models.PositiveIntegerField(default=0)
    content_text = models.TextField(blank=True)
    footer_text = models.TextField(blank=True)
    image_count = models.PositiveIntegerField(default=0)
    images_missing_alt = models.JSONField(default=list, blank=True)
    internal_links = models.JSONField(default=list, blank=True)
    external_link_count = models.PositiveIntegerField(default=0)
    inbound_link_count = models.PositiveIntegerField(default=0)
    schema_types = models.JSONField(default=list, blank=True)
    schema_raw = models.TextField(blank=True)
    seo_plugin = models.CharField(max_length=40, blank=True)

    page_type = models.CharField(max_length=30, choices=PAGE_TYPES, blank=True)
    topic = models.CharField(max_length=300, blank=True)
    intent = models.CharField(max_length=20, choices=INTENTS, blank=True)
    suggested_focus_query = models.CharField(max_length=300, blank=True)
    classified_by = models.CharField(max_length=20, blank=True)  # "ai" or "rules"

    last_crawled_at = models.DateTimeField(null=True, blank=True)

    # Never touched by fixes when pinned.
    pinned = models.BooleanField(default=False)

    # Filled in by the WordPress plugin (Phase 4): the raw SEO fields, not the rendered output.
    wp_object = models.CharField(max_length=60, blank=True)   # e.g. "post:123", "term:45", "front:posts"
    wp_modified_at = models.DateTimeField(null=True, blank=True)
    rm_title_raw = models.TextField(blank=True)
    rm_description_raw = models.TextField(blank=True)
    rm_focus_keyword = models.CharField(max_length=300, blank=True)
    wp_synced_at = models.DateTimeField(null=True, blank=True)

    mixed_content = models.JSONField(default=list, blank=True)  # http:// files on an https page

    # Google's own view of the page (Search Console URL Inspection), checked weekly.
    index_verdict = models.CharField(max_length=12, blank=True)       # PASS, PARTIAL, FAIL, NEUTRAL
    index_coverage = models.CharField(max_length=200, blank=True)     # e.g. "Crawled - currently not indexed"
    index_fetch = models.CharField(max_length=40, blank=True)         # e.g. SUCCESSFUL, SOFT_404
    google_canonical = models.URLField(max_length=1000, blank=True)
    google_last_crawl = models.DateTimeField(null=True, blank=True)
    index_checked_at = models.DateTimeField(null=True, blank=True)

    # Mobile speed (PageSpeed Insights), checked monthly on the pages that matter most.
    psi_score = models.PositiveSmallIntegerField(null=True, blank=True)   # Lighthouse performance, 0-100
    psi_field = models.CharField(max_length=10, blank=True)               # real visitors: FAST, AVERAGE, SLOW
    psi_lcp_ms = models.PositiveIntegerField(null=True, blank=True)
    psi_inp_ms = models.PositiveIntegerField(null=True, blank=True)
    psi_cls = models.FloatField(null=True, blank=True)
    psi_opportunities = models.JSONField(default=list, blank=True)        # [{"title", "ms"}]
    psi_checked_at = models.DateTimeField(null=True, blank=True)
    psi_error = models.CharField(max_length=400, blank=True)              # why the last speed test didn't finish
    psi_tried_at = models.DateTimeField(null=True, blank=True)

    # This page beside the sites above it in Google: see core/compare.py
    comparison = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["url"]
        constraints = [models.UniqueConstraint(fields=["site", "url"], name="unique_page_per_site")]

    def __str__(self):
        return self.url

    @property
    def path(self):
        p = urlparse(self.url)
        return (p.path or "/") + (f"?{p.query}" if p.query else "")

    @property
    def is_ok(self):
        return self.status_code is not None and 200 <= self.status_code < 300

    @property
    def is_noindex(self):
        return "noindex" in (self.meta_robots or "").lower()


class Issue(models.Model):
    CRITICAL, WARNING, NOTICE = "critical", "warning", "notice"
    SEVERITIES = [(CRITICAL, "Critical"), (WARNING, "Warning"), (NOTICE, "Notice")]
    SEVERITY_ORDER = {CRITICAL: 0, WARNING: 1, NOTICE: 2}

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="issues")
    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="issues", null=True, blank=True)
    code = models.CharField(max_length=60)
    severity = models.CharField(max_length=10, choices=SEVERITIES)
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True)
    rule = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["severity", "code"]
        indexes = [models.Index(fields=["site", "severity"])]

    def __str__(self):
        return f"{self.severity}: {self.title}"


# ============================================================ Phase 2: Google data

class GoogleAccount(models.Model):
    """One Google sign-in. Usually just the agency account that has access to every client property."""
    email = models.EmailField(unique=True)
    refresh_token_enc = models.TextField()
    access_token_enc = models.TextField(blank=True)
    access_expires_at = models.DateTimeField(null=True, blank=True)
    connected_at = models.DateTimeField(auto_now_add=True)
    last_error = models.TextField(blank=True)
    can_send_mail = models.BooleanField(default=False)  # granted gmail.send, so reports can go out from this address
    can_manage_gbp = models.BooleanField(default=False)  # granted business.manage (Google Business Profile)

    def __str__(self):
        return self.email


class UbersuggestAccount(models.Model):
    """The agency's Ubersuggest sign-in. One row."""
    client_id = models.CharField(max_length=300)
    refresh_token_enc = models.TextField(blank=True)
    access_token_enc = models.TextField(blank=True)
    access_expires_at = models.DateTimeField(null=True, blank=True)
    connected_at = models.DateTimeField()
    signed_out = models.BooleanField(default=False)  # the sign-in ended: a person has to connect again
    last_error = models.TextField(blank=True)
    projects = models.JSONField(default=list, blank=True)


class UbersuggestLink(models.Model):
    """Which Ubersuggest project belongs to a site, and what was last read from it."""
    site = models.OneToOneField(Site, on_delete=models.CASCADE, related_name="ubersuggest")
    project_id = models.CharField(max_length=100)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    next_update = models.DateField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    ai = models.JSONField(default=dict, blank=True)
    links = models.JSONField(default=dict, blank=True)  # sites linking here: see core/backlinks.py
    links_at = models.DateTimeField(null=True, blank=True)
    links_error = models.TextField(blank=True)


class TrackedKeyword(models.Model):
    """A keyword we follow in Google for a site. `source` says who measured it, so another data provider can sit beside this one."""
    RANKED, NOT_RANKED, UNSETTLED, PENDING = "ranked", "none", "unsettled", "pending"
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="tracked_keywords")
    source = models.CharField(max_length=20)
    keyword = models.CharField(max_length=200)
    loc_id = models.PositiveIntegerField()  # Google's location number, e.g. 2840 = United States
    language = models.CharField(max_length=10, default="en")
    state = models.CharField(max_length=10, choices=[(RANKED, "In the top 100"), (NOT_RANKED, "Not in the top 100"),
                                                     (UNSETTLED, "Still settling"), (PENDING, "First check running")])
    position = models.PositiveIntegerField(null=True, blank=True)
    previous = models.PositiveIntegerField(null=True, blank=True)
    previous_known = models.BooleanField(default=False)  # tells "wasn't in the top 100" from "no earlier check"
    volume = models.PositiveIntegerField(null=True, blank=True)
    difficulty = models.PositiveIntegerField(null=True, blank=True)
    url = models.CharField(max_length=500, blank=True)
    checked_on = models.DateField(null=True, blank=True)
    seen_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["site", "source", "keyword", "loc_id", "language"], name="one_row_per_tracked_keyword")]

    @property
    def change(self):
        """Places gained since the check before (positive is better)."""
        return self.previous - self.position if self.position and self.previous else None

    @property
    def entered(self):
        return bool(self.position and self.previous_known and not self.previous)

    @property
    def dropped_out(self):
        return self.state == self.NOT_RANKED and bool(self.previous)


class KeywordPosition(models.Model):
    """Weekly history, kept here so it survives a change of data provider. No position = not in the top 100 that day."""
    keyword = models.ForeignKey(TrackedKeyword, on_delete=models.CASCADE, related_name="history")
    date = models.DateField()
    position = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["keyword", "date"], name="one_position_per_day")]


class GoogleLink(models.Model):
    """Which Search Console and GA4 properties belong to a site."""
    site = models.OneToOneField(Site, on_delete=models.CASCADE, related_name="google")
    account = models.ForeignKey(GoogleAccount, on_delete=models.SET_NULL, null=True, blank=True)
    gsc_property = models.CharField(max_length=300, blank=True, help_text="e.g. sc-domain:example.com")
    ga4_property = models.CharField(max_length=60, blank=True, help_text="e.g. properties/123456789")
    ga4_name = models.CharField(max_length=200, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)


class PageDaily(models.Model):
    """Search Console totals for one URL on one day. Phase 5 uses this for before/after tracking."""
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="search_daily")
    url = models.URLField(max_length=1000)
    date = models.DateField()
    clicks = models.PositiveIntegerField(default=0)
    impressions = models.PositiveIntegerField(default=0)
    position = models.FloatField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["site", "url", "date"], name="unique_page_day")]
        indexes = [models.Index(fields=["site", "date"])]


class QueryStat(models.Model):
    """Last 28 days of Search Console data per page and query. Rebuilt on every sync."""
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="query_stats")
    url = models.URLField(max_length=1000)
    query = models.CharField(max_length=500)
    clicks = models.PositiveIntegerField(default=0)
    impressions = models.PositiveIntegerField(default=0)
    position = models.FloatField(default=0)

    class Meta:
        indexes = [models.Index(fields=["site", "url"]), models.Index(fields=["site", "position"])]

    @property
    def ctr(self):
        return self.clicks / self.impressions if self.impressions else 0

    @property
    def path(self):
        return urlparse(self.url).path or "/"


class AnalyticsDaily(models.Model):
    """GA4 organic landing-page results for one day."""
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="analytics_daily")
    path = models.CharField(max_length=1000)
    date = models.DateField()
    sessions = models.PositiveIntegerField(default=0)
    engaged_sessions = models.PositiveIntegerField(default=0)
    key_events = models.FloatField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["site", "path", "date"], name="unique_path_day")]
        indexes = [models.Index(fields=["site", "date"])]


# ============================================================ Phase 3: AI fixes

class Fix(models.Model):
    TITLE, META, ALT, FOCUS, SCHEMA, LINK, NOINDEX = (
        "title", "meta_description", "image_alt", "focus_keyword", "schema_local_business", "broken_link", "noindex")
    INTERNAL_LINK, REDIRECTED_LINK, REDIRECT, CANONICAL = "internal_link", "redirected_link", "redirect_301", "canonical"
    INDEX, HEADING, HTTPS, SCHEMA_CLEAN, SITEMAP_OUT, LLMS, AI_BOTS = (
        "index", "heading", "https_files", "schema_clean", "sitemap_out", "llms_txt", "allow_ai_bots")
    KINDS = [
        (TITLE, "Title"), (META, "Meta description"), (ALT, "Image alt text"),
        (FOCUS, "Focus keyword"), (SCHEMA, "LocalBusiness schema"), (LINK, "Broken link"),
        (NOINDEX, "Noindex page"), (INTERNAL_LINK, "Internal link"), (REDIRECTED_LINK, "Link through a redirect"),
        (REDIRECT, "301 redirect"), (CANONICAL, "Canonical"),
        (INDEX, "Show on Google"), (HEADING, "Main heading"), (HTTPS, "Files over https"), (SCHEMA_CLEAN, "Broken structured data"),
        (SITEMAP_OUT, "Sitemap entry"), (LLMS, "llms.txt"), (AI_BOTS, "AI crawlers"),
    ]
    # Made by the plugin as pages are sent out: see core/technical.py.
    TECHNICAL = (HEADING, HTTPS, SCHEMA_CLEAN, SITEMAP_OUT, LLMS, AI_BOTS)
    NEEDS_PLUGIN_19 = (INDEX, *TECHNICAL)
    # Someone should look at each of these: they can change how a page looks, or undo something done on purpose.
    ONE_AT_A_TIME = (HEADING, AI_BOTS, INDEX)
    # A person can rewrite the new value before approving.
    EDITABLE = (TITLE, META, ALT, FOCUS, LINK, INTERNAL_LINK, REDIRECTED_LINK, REDIRECT, LLMS)
    # Never applied by autopilot, whatever the track record.
    HUMAN_ONLY = (LINK, NOINDEX, INTERNAL_LINK, REDIRECT, CANONICAL, *NEEDS_PLUGIN_19)
    # Need the 1.3 plugin to apply.
    NEEDS_PLUGIN_13 = (INTERNAL_LINK, REDIRECTED_LINK, REDIRECT, CANONICAL)
    PROPOSED, REJECTED, APPROVED, APPLYING, APPLIED, VERIFIED, FAILED, REVERTED, SUPERSEDED = (
        "proposed", "rejected", "approved", "applying", "applied", "verified", "failed", "reverted", "superseded")
    STATUSES = [
        (PROPOSED, "Waiting for you"), (REJECTED, "Rejected"), (APPROVED, "Approved"), (APPLYING, "Applying"),
        (APPLIED, "Applied, not verified"), (VERIFIED, "Live and verified"), (FAILED, "Failed"),
        (REVERTED, "Rolled back"), (SUPERSEDED, "Replaced by a newer fix"),
    ]
    OPEN = (PROPOSED, APPROVED, APPLYING, APPLIED)
    AUTO, APPROVAL = "auto", "approval"

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="fixes")
    page = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="fixes", null=True, blank=True)
    kind = models.CharField(max_length=30, choices=KINDS)
    target = models.CharField(max_length=1000, blank=True, help_text="Image URL or broken link URL, when the fix is about one element")
    old_value = models.TextField(blank=True)
    new_value = models.TextField()
    rationale = models.TextField(blank=True)
    rules = models.JSONField(default=list, blank=True)
    confidence = models.FloatField(default=0)
    validation = models.JSONField(default=list, blank=True)
    reviewer_verdict = models.CharField(max_length=10, blank=True)
    reviewer_notes = models.TextField(blank=True)
    risk = models.CharField(max_length=10, default=APPROVAL)
    source_issue = models.CharField(max_length=60, blank=True)

    status = models.CharField(max_length=12, choices=STATUSES, default=PROPOSED)
    # "you", "override" (you approved what the checks or reviewer didn't; never counts toward autopilot), "reviewer", "autopilot"
    decided_by = models.CharField(max_length=12, blank=True)
    # Which person approved, rejected, or overrode it (with more than one login).
    decided_user = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    human_edited = models.BooleanField(default=False)
    # Learning: what the AI first wrote (kept when you edit), why you rejected it, and which lessons it followed.
    original_value = models.TextField(blank=True)
    reject_reason = models.CharField(max_length=500, blank=True)
    lessons_used = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    change_id = models.CharField(max_length=40, blank=True)
    error = models.TextField(blank=True)

    # Phase 5 tracking
    baseline = models.JSONField(default=dict, blank=True)
    outcome = models.JSONField(default=dict, blank=True)
    outcome_status = models.CharField(max_length=20, blank=True)  # improved, neutral, worse, too_little_data

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["site", "status"]), models.Index(fields=["kind", "status"])]

    def __str__(self):
        return f"{self.get_kind_display()} on {self.page or self.site}"

    @property
    def passed_validation(self):
        return all(c.get("ok") for c in self.validation if c.get("hard", True))

    @property
    def is_open(self):
        return self.status in self.OPEN


# ============================================================ Phase 4: WordPress connection

class SiteConnector(models.Model):
    site = models.OneToOneField(Site, on_delete=models.CASCADE, related_name="connector")
    secret_enc = models.TextField(blank=True)
    seo_plugin = models.CharField(max_length=20, blank=True)
    plugin_version = models.CharField(max_length=20, blank=True)
    wp_version = models.CharField(max_length=20, blank=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    # Page builder (Oxygen) edits: both this and the WordPress-side switch must be on.
    allow_builder = models.BooleanField(default=False)
    builder = models.CharField(max_length=20, blank=True)
    builder_allowed_wp = models.BooleanField(default=False)

    @property
    def builder_active(self):
        return self.allow_builder and self.builder_allowed_wp

    @property
    def is_connected(self):
        return bool(self.secret_enc and self.last_ok_at and not self.last_error)


# ============================================================ Phase 5: autopilot

class Autopilot(models.Model):
    site = models.OneToOneField(Site, on_delete=models.CASCADE, related_name="autopilot")
    enabled = models.BooleanField(default=False)
    kinds = models.JSONField(default=list, blank=True)
    rewrite_existing = models.BooleanField(default=False, help_text="Also rewrite titles and descriptions that already exist")
    auto_revert = models.BooleanField(default=True)
    max_per_run = models.PositiveIntegerField(default=25)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_run_summary = models.TextField(blank=True)


# ============================================================ App settings (edited on the Settings page)

class AppSettings(models.Model):
    """One row. Any value left blank falls back to .env, so existing setups keep working unchanged."""
    anthropic_key_enc = models.TextField(blank=True)
    ai_model_profile = models.CharField(max_length=80, blank=True)
    ai_model_classify = models.CharField(max_length=80, blank=True)

    google_client_id = models.CharField(max_length=300, blank=True)
    google_client_secret_enc = models.TextField(blank=True)

    report_email_to = models.TextField(blank=True, help_text="Comma-separated")
    email_from = models.CharField(max_length=200, blank=True)
    smtp_host = models.CharField(max_length=200, blank=True)
    smtp_port = models.PositiveIntegerField(null=True, blank=True)
    smtp_user = models.CharField(max_length=200, blank=True)
    smtp_password_enc = models.TextField(blank=True)
    smtp_tls = models.BooleanField(null=True, blank=True)
    email_provider = models.CharField(max_length=20, blank=True)  # postmark, mailgun, mailgun_eu, resend, sendgrid, smtp
    email_api_key_enc = models.TextField(blank=True)

    crawl_interval_days = models.PositiveIntegerField(null=True, blank=True)
    crawl_delay_seconds = models.FloatField(null=True, blank=True)
    default_max_pages = models.PositiveIntegerField(null=True, blank=True)
    fix_max_per_run = models.PositiveIntegerField(null=True, blank=True)
    autopilot_paused = models.BooleanField(null=True, blank=True)
    pagespeed_key_enc = models.TextField(blank=True)
    lockdown = models.BooleanField(default=False)  # only owners (superusers) can sign in; autopilot stops

    setup_hidden = models.BooleanField(default=False)
    lessons_checked_at = models.DateTimeField(null=True, blank=True)
    google_maps_key_enc = models.TextField(blank=True)
    openai_key_enc = models.TextField(blank=True)
    perplexity_key_enc = models.TextField(blank=True)
    gemini_key_enc = models.TextField(blank=True)
    openai_model = models.CharField(max_length=80, blank=True)
    gemini_model = models.CharField(max_length=80, blank=True)
    perplexity_model = models.CharField(max_length=80, blank=True)
    ai_visibility_runs = models.PositiveSmallIntegerField(null=True, blank=True)
    lessons_check_summary = models.CharField(max_length=300, blank=True)
    # Areas switched on for this server, once deployed (see areas.py).
    areas_live = models.JSONField(default=default_live, blank=True)
    scorecard = models.JSONField(default=dict, blank=True)  # the owner's targets: {kpi key: number}
    # Stripe, for billing (billing app). Test keys (sk_test_...) work too and are labelled on the Billing page.
    stripe_key_enc = models.TextField(blank=True)
    stripe_webhook_secret_enc = models.TextField(blank=True)
    # Twilio, for call tracking and texts (crm app).
    twilio_sid = models.CharField(max_length=64, blank=True)
    twilio_token_enc = models.TextField(blank=True)
    # Amazon SES, for client email (mailrocket app).
    aws_key_id = models.CharField(max_length=40, blank=True)
    aws_secret_enc = models.TextField(blank=True)
    aws_region = models.CharField(max_length=20, blank=True)
    # Social publishing apps (social app).
    meta_app_id = models.CharField(max_length=40, blank=True)
    meta_app_secret_enc = models.TextField(blank=True)
    linkedin_client_id = models.CharField(max_length=60, blank=True)
    linkedin_secret_enc = models.TextField(blank=True)
    inbound_email_domain = models.CharField(max_length=200, blank=True)   # replies to lead emails come back through SES here
    serp_key_enc = models.TextField(blank=True)                           # Serper.dev key for Copy Rocket's briefs
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=150, blank=True)

    class Meta:
        verbose_name = verbose_name_plural = "App settings"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


# ============================================================ Learning

class Lesson(models.Model):
    """Something Query Rocket learned from your decisions or from results. Only active lessons change how fixes are written."""
    SUGGESTED, ACTIVE, DISMISSED = "suggested", "active", "dismissed"
    STATUSES = [(SUGGESTED, "Waiting for you"), (ACTIVE, "In use"), (DISMISSED, "Dismissed")]
    EDITS, REJECTIONS, OVERRIDES, RESULTS = "edits", "rejections", "overrides", "results"
    SOURCES = [(EDITS, "Your edits"), (REJECTIONS, "Your rejections"), (OVERRIDES, "Your overrides"), (RESULTS, "28-day results")]

    kind = models.CharField(max_length=30, choices=Fix.KINDS)
    site = models.ForeignKey(Site, on_delete=models.CASCADE, null=True, blank=True, related_name="lessons",
                             help_text="Empty: applies to every site")
    text = models.TextField(help_text="The instruction the AI follows")
    why = models.TextField(blank=True, help_text="The evidence, in plain words")
    source = models.CharField(max_length=12, choices=SOURCES)
    evidence = models.JSONField(default=dict, blank=True)   # {"fix_ids": [...], "support": n, "stats": {...}}
    status = models.CharField(max_length=10, choices=STATUSES, default=SUGGESTED)
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_user = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    edited = models.BooleanField(default=False)

    class Meta:
        ordering = ["kind", "-created_at"]
        indexes = [models.Index(fields=["status", "kind"])]

    def __str__(self):
        return self.text[:80]


# ============================================================ Map pack coverage

class MapKeyword(models.Model):
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="map_keywords")
    keyword = models.CharField(max_length=200)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["keyword"]
        constraints = [models.UniqueConstraint(fields=["site", "keyword"], name="unique_map_keyword")]

    def __str__(self):
        return self.keyword

    @property
    def latest(self):
        return self.scans.filter(status=MapScan.DONE).first()


class MapScan(models.Model):
    QUEUED, RUNNING, DONE, FAILED = "queued", "running", "done", "failed"
    keyword = models.ForeignKey(MapKeyword, on_delete=models.CASCADE, related_name="scans")
    status = models.CharField(max_length=10, default=QUEUED)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    center_lat = models.FloatField()
    center_lng = models.FloatField()
    grid_size = models.PositiveSmallIntegerField()
    spacing_miles = models.FloatField()
    points = models.JSONField(default=list, blank=True)   # [{"lat", "lng", "rank" (None = not in top 20), "top": [place ids]}]
    avg_rank = models.FloatField(null=True, blank=True)    # counting "not found" as 21
    top3_pct = models.FloatField(null=True, blank=True)
    found_pct = models.FloatField(null=True, blank=True)
    competitors = models.JSONField(default=list, blank=True)  # [{"name", "place_id", "top3", "first"}]
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]


class PlaceName(models.Model):
    """Cache of business names for Google place IDs, so competitor names are looked up once."""
    place_id = models.CharField(max_length=300, primary_key=True)
    name = models.CharField(max_length=300)
    fetched_at = models.DateTimeField(auto_now=True)


# ============================================================ AI visibility

class AIPrompt(models.Model):
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="ai_prompts")
    text = models.CharField(max_length=400)
    active = models.BooleanField(default=True)
    added_by = models.CharField(max_length=10, default="ai")  # "ai" or "you"
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class AIScan(models.Model):
    QUEUED, RUNNING, DONE, FAILED = "queued", "running", "done", "failed"
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="ai_scans")
    status = models.CharField(max_length=10, default=QUEUED)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    engines = models.JSONField(default=list, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    progress = models.CharField(max_length=100, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]


class AIAnswer(models.Model):
    scan = models.ForeignKey(AIScan, on_delete=models.CASCADE, related_name="answers")
    prompt = models.ForeignKey(AIPrompt, on_delete=models.SET_NULL, null=True, related_name="answers")
    prompt_text = models.CharField(max_length=400)
    engine = models.CharField(max_length=20)
    run = models.PositiveSmallIntegerField(default=1)
    text = models.TextField(blank=True)
    citations = models.JSONField(default=list, blank=True)   # URLs or domains
    mentioned = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(null=True, blank=True)   # 1 = first business named
    cited = models.BooleanField(default=False)
    sentiment = models.CharField(max_length=10, blank=True)
    businesses = models.JSONField(default=list, blank=True)  # names in the order the answer gives them
    wrong_facts = models.JSONField(default=list, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["prompt_text", "engine", "run"]


# ---------------------------------------------------------------- operator console

class HealthSample(models.Model):
    """One reading every 5 minutes, taken by the worker. Also its heartbeat: no new rows = worker or beat is down."""
    taken_at = models.DateTimeField(auto_now_add=True, db_index=True)
    up = models.BooleanField(default=True)          # the public site answered /healthz
    response_ms = models.PositiveIntegerField(null=True, blank=True)
    cpu_pct = models.FloatField(null=True, blank=True)
    mem_pct = models.FloatField(null=True, blank=True)
    disk_pct = models.FloatField(null=True, blank=True)
    load1 = models.FloatField(null=True, blank=True)
    queue_len = models.PositiveIntegerField(null=True, blank=True)
    db_bytes = models.BigIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-taken_at"]


class SecurityEvent(models.Model):
    LOGIN_OK, LOGIN_FAILED, LOCKED_OUT, BLOCKED, ACTION = "login_ok", "login_failed", "locked_out", "blocked", "action"
    KINDS = [(LOGIN_OK, "Signed in"), (LOGIN_FAILED, "Failed sign-in"), (LOCKED_OUT, "Locked out"),
             (BLOCKED, "Blocked address turned away"), (ACTION, "Security change")]
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    kind = models.CharField(max_length=20, choices=KINDS)
    ip = models.GenericIPAddressField(null=True, blank=True)
    username = models.CharField(max_length=150, blank=True)  # who it was about (typed name for failures)
    actor = models.CharField(max_length=150, blank=True)     # who did it, for security changes
    detail = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-at"]
        indexes = [models.Index(fields=["kind", "at"])]


class BlockedIP(models.Model):
    ip = models.GenericIPAddressField(unique=True)
    reason = models.CharField(max_length=200, blank=True)
    added_by = models.CharField(max_length=150, blank=True)
    added_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)  # blank = until removed

    class Meta:
        ordering = ["-added_at"]


# ---------------------------------------------------------------- monthly checklists

TIERS = [("essentials", "Essentials"), ("growth", "Growth"), ("authority", "Authority")]
TIER_RANK = {"essentials": 1, "growth": 2, "authority": 3}


class ChecklistTemplateItem(models.Model):
    """One line of the agency's monthly SEO checklist. Each site's monthly list is copied from the lines its tier includes."""
    CATEGORIES = [("technical", "Technical health"), ("speed", "Site speed"), ("rankings", "On-page and rankings"),
                  ("offpage", "Off-page"), ("local", "Local SEO"), ("content", "Content ideas"),
                  ("agentic", "AI and agent readiness"), ("reporting", "Reporting"),
                  ("plan", "This month's plan"), ("general", "General"),
                  # older sections, kept so earlier months still read right
                  ("crawl", "Crawling and indexing"), ("onpage", "On-page"), ("links", "Links"),
                  ("schema", "Structured data"), ("health", "Site health")]
    AUTO_CHECKS = [
        ("", "None, tick by hand"),
        ("crawled", "Crawled this month"),
        ("no_critical", "No critical issues"),
        ("broken_links", "No broken links or error pages"),
        ("sitemap", "Sitemap is clean"),
        ("indexing", "Indexing checked this month, key pages indexed"),
        ("canonicals", "Canonicals are healthy"),
        ("titles_meta", "No missing or duplicate titles and descriptions"),
        ("alt_text", "No images missing alt text"),
        ("orphans", "No orphan pages"),
        ("speed", "Mobile speed tested this month"),
        ("schema", "Structured data valid, LocalBusiness in place"),
        ("fixes_reviewed", "No fixes waiting more than 7 days"),
        ("plugin", "WordPress plugin connected and up to date"),
        ("google_sync", "Google data synced this week"),
        ("robots", "robots.txt unchanged in the last month"),
        ("ssl", "HTTPS valid, no mixed content"),
        ("llms", "llms.txt in place"),
        ("ai_crawlers", "AI crawlers not blocked"),
        ("core_facts", "Phone and address in plain text"),
        ("rank_drops", "List of pages that dropped (to review)"),
        ("striking", "List of striking-distance searches (to review)"),
        ("ctr", "List of low-CTR searches (to review)"),
        ("report_ready", "Monthly report written"),
        ("report_qa", "Monthly report approved or sent"),
    ]
    LINKS = [
        ("", "No link"), ("overview", "Site overview"), ("fixes", "Fixes"), ("issues", "Issues & pages"),
        ("rankings", "Rankings to review"), ("results", "Results"), ("google", "Google tab"), ("map", "Map pack"),
        ("ai", "AI visibility"), ("connect", "WordPress tab"), ("report", "Monthly report"), ("site", "The live site"),
        ("wp_updates", "WordPress updates screen"), ("gsc_pages", "Search Console: Pages"),
        ("gsc_manual", "Search Console: Manual actions"), ("gsc_sitemaps", "Search Console: Sitemaps"),
        ("gsc_cwv", "Search Console: Core Web Vitals"), ("gsc_performance", "Search Console: Performance"),
        ("gsc_links", "Search Console: Links"), ("gbp", "Google Business Profile"),
    ]
    title = models.CharField(max_length=200)
    help = models.CharField(max_length=400, blank=True)
    # Which area's checklist it's on (see areas.py). Items outside SEO are business-wide: on the main site only.
    area = models.CharField(max_length=12, default="seo", db_index=True)
    category = models.CharField(max_length=20, choices=CATEGORIES, default="technical")
    tier = models.CharField(max_length=12, choices=TIERS, default="essentials")  # the lowest tier that includes it
    auto_check = models.CharField(max_length=30, choices=AUTO_CHECKS, blank=True)
    link = models.CharField(max_length=30, choices=LINKS, blank=True)  # where the task is done
    default_assignee = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    order = models.PositiveSmallIntegerField(default=100)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.title


class SiteChecklist(models.Model):
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="checklists")
    tier = models.CharField(max_length=12, choices=TIERS, blank=True)  # the site's tier when the month started
    month = models.DateField()  # first day of the month
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-month"]
        constraints = [models.UniqueConstraint(fields=["site", "month"], name="one_checklist_per_site_month")]


class ChecklistEntry(models.Model):
    checklist = models.ForeignKey(SiteChecklist, on_delete=models.CASCADE, related_name="entries")
    template = models.ForeignKey(ChecklistTemplateItem, on_delete=models.SET_NULL, null=True, blank=True, related_name="entries")
    title = models.CharField(max_length=200)
    help = models.CharField(max_length=400, blank=True)
    area = models.CharField(max_length=12, default="seo", db_index=True)
    plan_key = models.CharField(max_length=20, blank=True)  # set on tasks that come from the client's marketing plan
    category = models.CharField(max_length=20, choices=ChecklistTemplateItem.CATEGORIES, default="technical")
    tier = models.CharField(max_length=12, choices=TIERS, default="essentials")
    auto_check = models.CharField(max_length=30, blank=True)
    link = models.CharField(max_length=30, blank=True)
    order = models.PositiveSmallIntegerField(default=100)
    assignee = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="checklist_entries")
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    done_auto = models.BooleanField(default=False)

    class Meta:
        ordering = ["order", "id"]



class MonthCloseout(models.Model):
    """A client's month marked finished. Billing only charges a month that's closed out and at least 75% done
    (checklists.BILL_MIN_PCT). An owner can let a directly billed client through anyway; wholesale can't be."""
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="closeouts")
    month = models.DateField()
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    pct_at_close = models.PositiveSmallIntegerField(default=0)
    bill_anyway_by = models.CharField(max_length=150, blank=True)
    bill_anyway_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "month"], name="one_closeout_per_client_month")]


# ---------------------------------------------------------------- marketing plans

PERIODS = [("week", "a week"), ("month", "a month"), ("quarter", "a quarter")]


class PlanTemplate(models.Model):
    """A reusable marketing plan: which areas it includes, the SEO tier, what gets delivered how often, and a
    suggested price. Applying one to a client copies it; the client's copy can then be changed freely."""
    name = models.CharField(max_length=120, unique=True)
    description = models.CharField(max_length=400, blank=True)
    areas = models.JSONField(default=default_client_areas, blank=True)
    seo_tier = models.CharField(max_length=12, choices=TIERS, default="essentials")
    # [{"id": "k1", "area": "social", "what": "Social posts", "count": 3, "per": "week", "who": user id or None}]
    commitments = models.JSONField(default=list, blank=True)
    price_cents = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)
    order = models.PositiveSmallIntegerField(default=100)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class ClientPlan(models.Model):
    """A client's own marketing plan. Its commitments become tasks at the top of each month's checklists."""
    client = models.OneToOneField(Client, on_delete=models.CASCADE, related_name="plan")
    template = models.ForeignKey(PlanTemplate, on_delete=models.SET_NULL, null=True, blank=True, related_name="clients")
    name = models.CharField(max_length=120, blank=True)
    commitments = models.JSONField(default=list, blank=True)
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=150, blank=True)

    def __str__(self):
        return self.name or f"{self.client} plan"


# ---------------------------------------------------------------- monthly client reports

class MonthlyReport(models.Model):
    """One client report per site per month: built from Query Rocket's data, checked by a person, then emailed."""
    DRAFT, APPROVED, SENT = "draft", "approved", "sent"
    STATUSES = [(DRAFT, "Draft"), (APPROVED, "Approved"), (SENT, "Sent")]
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="reports")
    month = models.DateField()  # first day of the month it covers
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT)
    summary = models.TextField(blank=True)   # 2-3 plain-English sentences; AI drafts, a person edits
    next_steps = models.TextField(blank=True)
    data = models.JSONField(default=dict, blank=True)  # the numbers and lists, frozen when built
    built_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_to = models.CharField(max_length=500, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-month"]
        constraints = [models.UniqueConstraint(fields=["site", "month"], name="one_report_per_site_month")]


# ---------------------------------------------------------------- team invites

class TeamAccess(models.Model):
    """Which areas of the platform a team member can open (see areas.py). Owners always see everything.
    No row means the defaults (SEO and Local)."""
    user = models.OneToOneField("auth.User", on_delete=models.CASCADE, related_name="team_access")
    areas = models.JSONField(default=default_client_areas, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user} → {', '.join(self.areas or [])}"


class Invite(models.Model):
    """An emailed link that lets a new person pick their own username and password. Only a hash of the link is kept."""
    DAYS = 7
    email = models.EmailField()
    name = models.CharField(max_length=150, blank=True)
    is_staff = models.BooleanField(default=False)
    areas = models.JSONField(default=default_client_areas, blank=True)  # copied to TeamAccess when accepted
    token_hash = models.CharField(max_length=64, unique=True)
    invited_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    user = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # An invite for someone at a client's business (the client portal), not for the agency team.
    client = models.ForeignKey("Client", on_delete=models.CASCADE, null=True, blank=True, related_name="portal_invites")
    client_can_edit = models.BooleanField(default=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def expired(self):
        return self.expires_at <= timezone.now()

    @property
    def usable(self):
        return self.accepted_at is None and not self.expired


class ClientAccess(models.Model):
    """Someone at a client's business who signs in to see their own leads and calls (the client portal).
    They only ever see their own business and never any of the agency's apps."""
    user = models.OneToOneField("auth.User", on_delete=models.CASCADE, related_name="client_access")
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="portal_users")
    can_edit = models.BooleanField(default=True)   # change stages, add notes and follow-ups; off = look only
    invited_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} at {self.client}"
