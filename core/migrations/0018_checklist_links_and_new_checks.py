"""Give every plan task a link to where it's done, and switch on the new automatic checks."""
from django.db import migrations

# title: (auto_check, link)
SET = {
    "No new 404s, redirect chains or broken internal links": ("broken_links", "issues"),
    "Page indexing report reviewed": ("indexing", "gsc_pages"),
    "No manual actions or security issues": ("", "gsc_manual"),
    "XML sitemap is current and submitted": ("sitemap", "gsc_sitemaps"),
    "robots.txt hasn't changed unexpectedly": ("robots", "issues"),
    "No duplicate or missing titles and meta descriptions": ("titles_meta", "issues"),
    "Canonical tags right on key pages": ("canonicals", "issues"),
    "SSL valid, no mixed content": ("ssl", "issues"),
    "Key pages look right on a phone": ("", "site"),
    "Waiting fixes reviewed": ("fixes_reviewed", "fixes"),
    "Query Rocket plugin connected and up to date": ("plugin", "connect"),
    "Google data is syncing": ("google_sync", "google"),
    "PageSpeed run on the homepage and key pages": ("speed", "overview"),
    "Core Web Vitals trend checked for regressions": ("", "gsc_cwv"),
    "No new large images or scripts since last month": ("", "issues"),
    "Plugin and theme updates reviewed for bloat": ("", "wp_updates"),
    "Monthly report filled in with a plain-English summary": ("report_ready", "report"),
    "Issues found are flagged with next steps": ("", "report"),
    "Ranking report pulled for tracked keywords": ("", "results"),
    "Pages that dropped more than 5 positions investigated": ("rank_drops", "rankings"),
    "Striking-distance keywords flagged (positions 8 to 15)": ("striking", "rankings"),
    "Clicks, impressions and CTR outliers reviewed": ("ctr", "rankings"),
    "Key page titles, H1s and meta weren't overwritten": ("", "issues"),
    "Images have alt text": ("alt_text", "fixes"),
    "Orphan pages linked from related pages": ("orphans", "fixes"),
    "New referring domains checked": ("", "gsc_links"),
    "Backlink pace noted": ("", "gsc_links"),
    "Briefs written for striking-distance keywords": ("", "rankings"),
    "Title and meta test ideas for low-CTR pages": ("", "rankings"),
    "Toxic link check": ("", "gsc_links"),
    "Backlink pace compared with expectations": ("", "gsc_links"),
    "Google Business Profile reviews, Q&A and insights reviewed": ("", "gbp"),
    "Google Business Profile posts going out": ("", "gbp"),
    "Local pack rankings checked": ("", "map"),
    "Competitor gap check (quarterly)": ("", "map"),
    "llms.txt checked or created": ("llms", "issues"),
    "Structured data audit": ("schema", "issues"),
    "Clean text extraction test": ("", "site"),
    "AI crawler policy in robots.txt checked": ("ai_crawlers", "issues"),
    "Agent view matches the browser view": ("", "site"),
    "Core facts on the site in plain text": ("core_facts", "issues"),
    "AI answer engine visibility checked": ("", "ai"),
    "Report QA'd before it goes out": ("report_qa", "report"),
}


def apply(apps, schema_editor):
    Item = apps.get_model("core", "ChecklistTemplateItem")
    Entry = apps.get_model("core", "ChecklistEntry")
    for title, (auto, link) in SET.items():
        items = Item.objects.filter(title=title)
        items.update(auto_check=auto, link=link)
        Entry.objects.filter(template__in=items, done_at=None).update(auto_check=auto, link=link)
        Entry.objects.filter(template__in=items).exclude(done_at=None).update(link=link)


class Migration(migrations.Migration):
    dependencies = [("core", "0017_tech_checks_reports_links")]
    operations = [migrations.RunPython(apply, migrations.RunPython.noop)]
