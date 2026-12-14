"""A starter monthly technical SEO checklist. Edit it any time under Checklists > Edit the checklist."""
from django.db import migrations

STARTER = [
    # (category, title, help, auto_check)
    ("crawl", "Crawl the site and review new issues", "Query Rocket recrawls on its schedule; open the site's issues after.", "crawled"),
    ("crawl", "Key pages are in Google's index", "Search Console > Pages. Query Rocket asks Google about each page weekly.", "indexing"),
    ("crawl", "Sitemap lists only live, indexable pages", "No redirects, noindex pages, or blocked pages in the sitemap.", "sitemap"),
    ("crawl", "robots.txt isn't blocking anything important", "Worth a look after theme, plugin or host changes.", ""),
    ("crawl", "No manual actions or security issues in Search Console", "Search Console > Security & Manual Actions.", ""),
    ("crawl", "Canonicals point at the right pages", "", "canonicals"),
    ("onpage", "No missing or duplicate titles and meta descriptions", "", "titles_meta"),
    ("onpage", "New images have alt text", "", "alt_text"),
    ("onpage", "Waiting fixes reviewed", "Approve, edit or reject what Query Rocket wrote.", "fixes_reviewed"),
    ("links", "Broken links and error pages fixed", "Use Fix it yourself for anything the AI didn't cover.", "broken_links"),
    ("links", "Orphan pages linked from related pages", "", "orphans"),
    ("links", "Old addresses that still get visits are redirected", "Search Console > Pages > Not found (404).", ""),
    ("speed", "Mobile speed tested on key pages", "", "speed"),
    ("speed", "Core Web Vitals report reviewed in Search Console", "Search Console > Core Web Vitals.", ""),
    ("schema", "Structured data is valid and LocalBusiness is in place", "", "schema"),
    ("local", "Google Business Profile is current and new reviews have replies", "Hours, services, photos, posts.", ""),
    ("local", "Name, address and phone match on the site and the profile", "", ""),
    ("health", "WordPress core, plugins and theme are updated", "By you or the host. Check nothing broke after.", ""),
    ("health", "Backups ran and the HTTPS certificate is valid", "", ""),
    ("health", "Query Rocket plugin connected and up to date", "", "plugin"),
    ("health", "Google data is syncing", "", "google_sync"),
]


def add(apps, schema_editor):
    Item = apps.get_model("core", "ChecklistTemplateItem")
    if Item.objects.exists():
        return
    Item.objects.bulk_create([Item(category=c, title=t, help=h, auto_check=a, order=(i + 1) * 10)
                              for i, (c, t, h, a) in enumerate(STARTER)])


class Migration(migrations.Migration):
    dependencies = [("core", "0013_monthly_checklists")]
    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
