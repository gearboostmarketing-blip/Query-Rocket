"""The WordPress plugin that this copy of Query Rocket ships. Client sites read it here to update themselves."""
import hashlib
import io
import re
import zipfile
from functools import lru_cache

from django.conf import settings

ZIP = settings.BASE_DIR / "wordpress-plugin" / "query-rocket-connector.zip"
MAIN = "query-rocket-connector/query-rocket-connector.php"
# Shown in WordPress under "View details". Newest version first; keep it short and plain.
NOTES = {
    "1.9.0": ["Fixes main headings, http files and broken structured data without editing the page.",
              "Takes pages that shouldn't be there out of the sitemap.",
              "Can add llms.txt, unblock AI crawlers and let Google show a hidden page again."],
    "1.8.0": ["Updates now arrive on the WordPress Plugins screen.",
              "Fixes no longer strip embeds, forms or scripts from a page.",
              "Undoing a fix keeps edits made on the page since.",
              "Orders are counted once, when they are paid."],
}


@lru_cache(maxsize=1)
def release():
    data = ZIP.read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        head = z.read(MAIN)[:3000].decode("utf-8", "replace")

    def field(name):
        m = re.search(rf"^\s*\*\s*{re.escape(name)}:\s*(.+?)\s*$", head, re.M)
        return m.group(1) if m else ""
    return {"data": data, "version": field("Version"), "requires": field("Requires at least"),
            "requires_php": field("Requires PHP"), "sha256": hashlib.sha256(data).hexdigest()}


def hub_address():
    return f"https://{settings.DOMAIN}" if settings.DOMAIN else ""
