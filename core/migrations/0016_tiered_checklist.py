"""Swap the generic starter checklist for GearBoost's three SEO tiers.

Essentials: technical health, site speed and reporting.
Growth: everything in Essentials, plus on-page and rankings, light off-page, and content ideas.
Authority: everything in Growth, plus full off-page, local SEO, AI and agent readiness, and report QA.
"""
from django.db import migrations

OLD_STARTER = {
    "Crawl the site and review new issues", "Key pages are in Google's index", "Sitemap lists only live, indexable pages",
    "robots.txt isn't blocking anything important", "No manual actions or security issues in Search Console",
    "Canonicals point at the right pages", "No missing or duplicate titles and meta descriptions", "New images have alt text",
    "Waiting fixes reviewed", "Broken links and error pages fixed", "Orphan pages linked from related pages",
    "Old addresses that still get visits are redirected", "Mobile speed tested on key pages",
    "Core Web Vitals report reviewed in Search Console", "Structured data is valid and LocalBusiness is in place",
    "Google Business Profile is current and new reviews have replies", "Name, address and phone match on the site and the profile",
    "WordPress core, plugins and theme are updated", "Backups ran and the HTTPS certificate is valid",
    "Query Rocket plugin connected and up to date", "Google data is syncing",
}

E, G, A = "essentials", "growth", "authority"
TIERED = [
    # (tier, category, title, hint, auto_check)
    (E, "technical", "No new 404s, redirect chains or broken internal links", "Query Rocket's crawl finds these. Fix it yourself covers what the AI doesn't.", "broken_links"),
    (E, "technical", "Page indexing report reviewed", "Search Console > Pages. Query Rocket asks Google about each page weekly.", "indexing"),
    (E, "technical", "No manual actions or security issues", "Search Console > Security & Manual Actions.", ""),
    (E, "technical", "XML sitemap is current and submitted", "Only live, indexable pages in it.", "sitemap"),
    (E, "technical", "robots.txt hasn't changed unexpectedly", "Worth a look after theme, plugin or host changes.", ""),
    (E, "technical", "No duplicate or missing titles and meta descriptions", "", "titles_meta"),
    (E, "technical", "Canonical tags right on key pages", "", "canonicals"),
    (E, "technical", "SSL valid, no mixed content", "Padlock shows on the homepage and key pages.", ""),
    (E, "technical", "Key pages look right on a phone", "Spot-check the homepage and 2 or 3 service pages.", ""),
    (E, "technical", "Waiting fixes reviewed", "Approve, edit or reject what Query Rocket wrote.", "fixes_reviewed"),
    (E, "technical", "Query Rocket plugin connected and up to date", "", "plugin"),
    (E, "technical", "Google data is syncing", "Search Console and GA4 linked and current.", "google_sync"),
    (E, "speed", "PageSpeed run on the homepage and key pages", "Query Rocket tests mobile speed monthly.", "speed"),
    (E, "speed", "Core Web Vitals trend checked for regressions", "Search Console > Core Web Vitals (LCP, INP, CLS).", ""),
    (E, "speed", "No new large images or scripts since last month", "", ""),
    (E, "speed", "Plugin and theme updates reviewed for bloat", "", ""),
    (E, "reporting", "Monthly report filled in with a plain-English summary", "2 or 3 sentences the client can read in a minute.", ""),
    (E, "reporting", "Issues found are flagged with next steps", "", ""),
    (G, "rankings", "Ranking report pulled for tracked keywords", "Results > Queries, compared with last month.", ""),
    (G, "rankings", "Pages that dropped more than 5 positions investigated", "", ""),
    (G, "rankings", "Striking-distance keywords flagged (positions 8 to 15)", "", ""),
    (G, "rankings", "Clicks, impressions and CTR outliers reviewed", "Search Console > Performance.", ""),
    (G, "rankings", "Key page titles, H1s and meta weren't overwritten", "Spot-check 2 or 3 key pages.", ""),
    (G, "rankings", "Images have alt text", "", "alt_text"),
    (G, "rankings", "Orphan pages linked from related pages", "", "orphans"),
    (G, "offpage", "New referring domains checked", "", ""),
    (G, "offpage", "Backlink pace noted", "Flag it if the pace looks off.", ""),
    (G, "content", "Briefs written for striking-distance keywords", "", ""),
    (G, "content", "Title and meta test ideas for low-CTR pages", "", ""),
    (G, "content", "Ideas logged to the shared backlog", "", ""),
    (A, "offpage", "Toxic link check", "", ""),
    (A, "offpage", "Backlink pace compared with expectations", "", ""),
    (A, "offpage", "Name, address and phone consistent across listings", "", ""),
    (A, "local", "Google Business Profile reviews, Q&A and insights reviewed", "Flag unanswered reviews.", ""),
    (A, "local", "Google Business Profile posts going out", "", ""),
    (A, "local", "Local pack rankings checked", "Map pack tab: run a scan if this month's is missing.", ""),
    (A, "content", "Competitor gap check (quarterly)", "", ""),
    (A, "content", "Seasonal and industry angles noted", "", ""),
    (A, "agentic", "llms.txt checked or created", "", ""),
    (A, "agentic", "Structured data audit", "", "schema"),
    (A, "agentic", "Clean text extraction test", "Key facts readable without scripts or styling.", ""),
    (A, "agentic", "AI crawler policy in robots.txt checked", "GPTBot, ClaudeBot, PerplexityBot and others allowed or blocked on purpose.", ""),
    (A, "agentic", "Agent view matches the browser view", "Spot-check that what an AI agent sees matches what people see.", ""),
    (A, "agentic", "Core facts on the site in plain text", "Services, areas, hours, phone.", ""),
    (A, "agentic", "AI answer engine visibility checked", "AI visibility tab.", ""),
    (A, "reporting", "Report QA'd before it goes out", "", ""),
]


def swap(apps, schema_editor):
    Item = apps.get_model("core", "ChecklistTemplateItem")
    Entry = apps.get_model("core", "ChecklistEntry")
    SiteChecklist = apps.get_model("core", "SiteChecklist")
    old = Item.objects.filter(title__in=OLD_STARTER)
    # Lists started from the old starter are only hours old: drop the ones nobody has ticked by hand,
    # so they're rebuilt from the tiers next time they're opened.
    touched = set(Entry.objects.exclude(done_by=None).values_list("checklist_id", flat=True))
    SiteChecklist.objects.exclude(id__in=touched).filter(entries__template__in=old).distinct().delete()
    old.update(active=False)
    have = set(Item.objects.filter(active=True).values_list("title", flat=True))
    Item.objects.bulk_create([
        Item(tier=t, category=c, title=title, help=h, auto_check=a, order=(i + 1) * 10)
        for i, (t, c, title, h, a) in enumerate(TIERED) if title not in have])


class Migration(migrations.Migration):
    dependencies = [("core", "0015_seo_tiers")]
    operations = [migrations.RunPython(swap, migrations.RunPython.noop)]
