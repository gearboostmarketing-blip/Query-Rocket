"""Turn crawl issues and search data into proposed fixes: propose (AI) -> validate (code) -> review (second AI)."""
import json
import logging
from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

from . import ai, ai_fix, conf, metrics, technical
from .models import Fix, PageDaily, QueryStat
from .validators import failures, validate

log = logging.getLogger(__name__)

SKIP_TYPES = {"legal", "utility"}
CONTENT_TYPES = {"home", "service", "location", "service_location", "product", "product_category", "blog_post", "about", "faq", "gallery", "contact", "blog_index", "other"}
# Fix kinds that may ever run without a human (Phase 5 still requires the trust gate).
AUTO_ELIGIBLE = {Fix.ALT, Fix.FOCUS, Fix.SCHEMA, Fix.REDIRECTED_LINK}
# Worked out by code alone: no AI writes or reviews these, so they're made even with AI off.
NO_AI = {Fix.REDIRECTED_LINK, Fix.CANONICAL, *Fix.TECHNICAL}
KEY_PAGE_TYPES = {"service", "location", "service_location", "product_category"}
LINK_SOURCE_SKIP = {"legal", "utility", "contact"}
STOP = set("a an and are as at be by for from has have how in into is it its of on or our the their this to was we what when where which who why will with you your near me best top cheap".split())
CHURN_DAYS = 30


def _editable(page):
    return page.is_ok and not page.pinned and not page.is_noindex and not page.redirect_to


def _eligible(page):
    return _editable(page) and page.page_type not in SKIP_TYPES


def changed_by_human(page):
    """Someone edited this page in the last two weeks, so its wording is left alone. Gaps and broken links are still fixed."""
    return page.wp_modified_at and page.wp_modified_at > timezone.now() - timedelta(days=14) and not page.fixes.filter(
        applied_at__gte=page.wp_modified_at - timedelta(minutes=5)).exists()


def _turned_down(qs, asked):
    """Fixes said no to lately. When a person presses the button, drafts that only failed the checks or the reviewer
    get another try after a day; ones a person rejected still don't."""
    recent = timezone.now() - timedelta(days=CHURN_DAYS)
    no = qs.filter(status__in=[Fix.REJECTED, Fix.FAILED], created_at__gte=recent)
    if asked:
        no = no.exclude(decided_by__in=["checks", "reviewer"], created_at__lt=timezone.now() - timedelta(days=1))
    return no.exists()


def _has_open_or_recent(page, kind, target="", asked=False):
    qs = Fix.objects.filter(page=page, kind=kind, target=target)
    recent = timezone.now() - timedelta(days=CHURN_DAYS)
    # Don't re-propose what's open, just went live, or was rejected recently (by you, the reviewer, or the checks):
    # regenerating rejected fixes every run would cost money and bury the queue.
    return (qs.filter(status__in=Fix.OPEN).exists()
            or qs.filter(status=Fix.VERIFIED, applied_at__gte=recent).exists() or _turned_down(qs, asked))


def build_context(site, page, others):
    profile = site.profile or {}
    qrows = list(QueryStat.objects.filter(site=site, url=page.url).order_by("-impressions")[:15])
    top_query = qrows[0].query if qrows else ""
    focus = page.rm_focus_keyword.split(",")[0].strip() if page.rm_focus_keyword else (page.suggested_focus_query or top_query)
    return {
        "url": page.url, "page_type": page.page_type, "topic": page.topic, "profile": profile,
        "profile_confirmed": site.profile_confirmed,
        "title_now": page.title, "meta_now": page.meta_description, "h1": " | ".join(page.h1s),
        "headings": [h["text"] for h in page.headings], "content": page.content_text, "footer": page.footer_text,
        "focus_query": focus,
        "queries": [q.query for q in qrows],
        "query_rows": [{"search": q.query, "position": q.position, "impressions": q.impressions, "clicks": q.clicks} for q in qrows],
        "other_titles": [p.title for p in others if p.id != page.id and p.title] + _pending(site, page, Fix.TITLE),
        "other_metas": [p.meta_description for p in others if p.id != page.id and p.meta_description] + _pending(site, page, Fix.META),
    }


def _words(text):
    import re
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in STOP}


def link_sources(site, dest, limit=3):
    """Pages that could naturally link to `dest`: on topic, editable, and not already linking there."""
    want = _words(" ".join([dest.topic, dest.title, " ".join(dest.h1s or []), dest.rm_focus_keyword, dest.suggested_focus_query]))
    if not want:
        return []
    busy = set(Fix.objects.filter(site=site, kind=Fix.INTERNAL_LINK, status__in=Fix.OPEN).values_list("page_id", flat=True))
    scored = []
    for p in site.pages.filter(status_code=200, redirect_to="").exclude(id=dest.id):
        if not _eligible(p) or p.page_type in LINK_SOURCE_SKIP or not p.content_text or p.id in busy:
            continue
        if p.wp_object and not p.wp_object.startswith("post:"):
            continue  # the plugin can only edit posts and pages
        if dest.url in {l.get("url") for l in (p.internal_links or [])}:
            continue
        hits = len(want & _words(p.content_text))
        if hits >= 2:
            scored.append((hits, p.inbound_link_count, p))
    scored.sort(key=lambda t: (-t[0], -t[1]))
    return [p for _, _, p in scored[:limit]]


def final_url(by_url, url, hops=5):
    """Follow redirects through crawled pages to the live page at the end, or None."""
    seen = set()
    while hops and url in by_url and url not in seen:
        seen.add(url)
        p = by_url[url]
        if p.redirect_to:
            url, hops = p.redirect_to, hops - 1
            continue
        return url if p.is_ok and not p.is_noindex else None
    return None


def _pending(site, page, kind):
    """Values already proposed or live for other pages, so two new fixes can't collide."""
    return list(Fix.objects.filter(site=site, kind=kind).exclude(page=page)
                .filter(status__in=[*Fix.OPEN, Fix.VERIFIED]).values_list("new_value", flat=True))


def local_business_schema(site, home):
    p = site.profile or {}
    data = {
        "@context": "https://schema.org",
        "@type": p.get("schema_type") or "LocalBusiness",
        "name": p.get("business_name"),
        "url": site.url,
    }
    if p.get("phone"):
        data["telephone"] = p["phone"]
    if p.get("email"):
        data["email"] = p["email"]
    if p.get("address"):
        data["address"] = {"@type": "PostalAddress", "streetAddress": p["address"]}
    if p.get("service_areas"):
        data["areaServed"] = p["service_areas"]
    if p.get("hours"):
        data["openingHours"] = p["hours"]  # shown for review; a human should convert to Mo-Fr 08:00-17:00 format if needed
    return json.dumps(data, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------- candidates

def _link_candidates(site, page, codes, by_url):
    """Broken and roundabout links are fixed on every page, policy pages and freshly edited ones included."""
    for code, kind in (("links_broken", Fix.LINK), ("links_redirect", Fix.REDIRECTED_LINK)):
        if code not in codes:
            continue
        for issue in site.issues.filter(page=page, code=code):
            for url in (x.strip() for x in issue.detail.splitlines()):
                if url.startswith(("http", "/")) and (kind == Fix.LINK or final_url(by_url, url)):
                    yield page, kind, url[:1000], url, code


def candidates(site, asked=False):
    """Yield (page, kind, target, old_value, source_issue) worth proposing a fix for."""
    pages = {p.id: p for p in site.pages.all()}
    by_url = {p.url: p for p in pages.values()}
    issues = defaultdict(set)
    for i in site.issues.exclude(page=None).values("page_id", "code"):
        issues[i["page_id"]].add(i["code"])
    low_ctr = {r["url"] for r in metrics.low_ctr_pages(site)}

    from .connector import PLUGIN_19, _plugin_at_least
    if _plugin_at_least(site, PLUGIN_19):
        yield from technical.candidates(site, pages, issues)
    seen_images = set()
    for pid, page in pages.items():
        if not _editable(page):
            continue
        codes = issues.get(pid, set())
        yield from _link_candidates(site, page, codes, by_url)
        if not _eligible(page):
            continue
        hands_off = changed_by_human(page) and not asked
        title_codes = codes & {"title_missing", "title_too_wide", "title_duplicate", "title_short"}
        if (title_codes or page.url in low_ctr) and not (hands_off and page.title.strip()):
            yield page, Fix.TITLE, "", page.title, sorted(title_codes)[0] if title_codes else "low_ctr"
        meta_codes = codes & {"meta_missing", "meta_too_wide", "meta_duplicate"}
        if (meta_codes or page.url in low_ctr) and not (hands_off and page.meta_description.strip()):
            yield page, Fix.META, "", page.meta_description, sorted(meta_codes)[0] if meta_codes else "low_ctr"
        if "img_alt_missing" in codes:
            for src in page.images_missing_alt:
                if src not in seen_images and src != "(no src)":
                    seen_images.add(src)
                    yield page, Fix.ALT, src[:1000], "", "img_alt_missing"
        if page.wp_synced_at and not page.rm_focus_keyword and page.page_type in CONTENT_TYPES - {"contact", "gallery"}:
            yield page, Fix.FOCUS, "", "", "focus_missing"
        if "local_schema_missing" in codes and site.profile_confirmed:
            yield page, Fix.SCHEMA, "", "", "local_schema_missing"
        canon = codes & {"canonical_broken", "canonical_to_noindex", "canonical_missing"}
        if canon and page.wp_object.startswith(("post:", "term:")):
            yield page, Fix.CANONICAL, "", page.canonical, sorted(canon)[0]
        # Pages that need links pointing at them: orphans, pages Google hasn't found or crawled, thinly linked key pages.
        weak = page.page_type in KEY_PAGE_TYPES and page.inbound_link_count <= 1
        unseen = page.index_verdict in ("FAIL", "NEUTRAL") and any(
            w in (page.index_coverage or "").lower() for w in ("unknown", "discovered"))
        if ("orphan" in codes or unseen or weak) and page.path != "/":
            yield page, Fix.INTERNAL_LINK, page.url[:1000], "", "orphan" if "orphan" in codes else ("not_indexed" if unseen else "few_links")

    # Missing pages that people or links still reach: a 301 to the right live page keeps them (and their signals).
    clicked = set(PageDaily.objects.filter(site=site, clicks__gt=0).values_list("url", flat=True).distinct())
    for page in pages.values():
        if page.status_code in (404, 410) and not page.pinned and (page.inbound_link_count or page.url in clicked) \
                and page.path != "/":
            yield page, Fix.REDIRECT, "", page.url, "http_error"


# ---------------------------------------------------------------- pipeline

def _focus_keyword(ctx):
    """Deterministic pick: best real search for the page, else the AI's suggested search."""
    for q in ctx["query_rows"]:
        words = q["search"].split()
        if 2 <= len(words) <= 6 and q["impressions"] >= 10:
            return {"value": q["search"].lower(), "rationale": f"The search this page gets the most impressions for ({q['impressions']} in 28 days).",
                    "rules_cited": ["rankmath.focus-keyword"], "confidence": 0.9}
    if ctx.get("focus_query"):
        return {"value": ctx["focus_query"].lower(), "rationale": "No search data yet, so this uses the search Query Rocket expects customers to type for this page.",
                "rules_cited": ["rankmath.focus-keyword"], "confidence": 0.7}
    return None


def propose_one(site, page, kind, target, old, source, others, live_pages):
    if kind == Fix.INTERNAL_LINK:
        return _propose_internal_link(site, page, source, others, live_pages)
    ctx = build_context(site, page, others)
    ctx["target"] = target
    ctx["live_pages"] = live_pages
    ctx["live_urls"] = [u for u, _ in live_pages]
    from .learning import active_for
    ctx["lessons"] = active_for(site, kind)

    if kind == Fix.SCHEMA:
        out = {"value": local_business_schema(site, page), "rationale": "Adds LocalBusiness structured data built from the business profile you confirmed.",
               "rules_cited": ["google.local-business", "google.structured-data"], "confidence": 0.9}
    elif kind == Fix.REDIRECTED_LINK:
        dest = final_url({p.url: p for p in site.pages.all()}, target)
        if not dest:
            return None
        out = {"value": dest, "rationale": f"This link goes through a redirect before reaching {dest}. Pointing it straight there saves visitors and Google a hop.",
               "rules_cited": ["google.links"], "confidence": 0.97}
    elif kind == Fix.CANONICAL:
        out = {"value": page.url, "rationale": (f"The canonical points to {old}, which is broken, redirecting or noindex. That can drop this page from Google." if old else
                                                     "The page doesn't say which address is its main one.") + " Pointing it at the page itself is the safe default.",
               "rules_cited": ["google.canonical"], "confidence": 0.9}
    elif kind in Fix.TECHNICAL:
        found = technical.value(site, page, kind, source)
        if not found:
            return None
        out = {"value": found[0], "rationale": found[2], "rules_cited": [], "confidence": 0.95}
    elif kind == Fix.FOCUS:
        out = _focus_keyword(ctx)
        if not out:
            return None
    else:
        out = ai_fix.propose(kind, ctx)
        if out["value"].strip().upper() == "NONE":
            return None  # nothing fits: no fix is better than a forced one

    checks = validate(kind, out["value"], ctx)
    if failures(checks) and kind not in (Fix.SCHEMA, Fix.FOCUS, *NO_AI):
        out = ai_fix.propose(kind, ctx, feedback=[f"{c['check']}: {c['note']}".strip(": ") for c in failures(checks)])
        checks = validate(kind, out["value"], ctx)

    fix = Fix(site=site, page=page, kind=kind, target=target, old_value=old or "", new_value=out["value"].strip(),
              rationale=out.get("rationale", ""), rules=[r for r in out.get("rules_cited", []) if r],
              confidence=float(out.get("confidence") or 0), validation=checks, source_issue=source,
              lessons_used=[l.id for l in ctx["lessons"]] if kind not in (Fix.SCHEMA, Fix.FOCUS) else [])

    if failures(checks):
        fix.status, fix.decided_by = Fix.REJECTED, "checks"
        fix.reviewer_notes = "Failed automated checks: " + "; ".join(c["check"] for c in failures(checks))
    elif kind in NO_AI:
        fix.reviewer_verdict, fix.reviewer_notes = "approve", "Worked out by code from the crawl, so no AI review was needed."
    else:
        verdict = ai_fix.review(kind, ctx, old, fix.new_value, fix.rationale, fix.rules, checks)
        fix.reviewer_verdict = verdict.get("decision", "")
        fix.reviewer_notes = verdict.get("reason", "") + ("\n" + "\n".join(verdict.get("concerns", [])) if verdict.get("concerns") else "")
        if fix.reviewer_verdict != "approve":
            fix.status, fix.decided_by = Fix.REJECTED, "reviewer"

    return _finish_fix(fix, page, kind, old)


def _finish_fix(fix, page, kind, old):
    homepage = page.path == "/"
    filling_blank = kind in (Fix.TITLE, Fix.META) and not (old or "").strip()
    fix.risk = Fix.AUTO if ((kind in AUTO_ELIGIBLE or filling_blank) and not homepage and fix.confidence >= 0.8) else Fix.APPROVAL
    if fix.status == Fix.REJECTED:
        fix.decided_at = timezone.now()
    fix.save()
    return fix


def _propose_internal_link(site, dest, source_issue, others, live_pages):
    """Pick a page that should link to `dest`, then have the AI choose a phrase already on it to turn into the link."""
    live = {u for u, _ in live_pages}
    if dest.url not in live:
        return None
    from .learning import active_for
    for src in link_sources(site, dest):
        ctx = build_context(site, src, others)
        ctx.update(target=dest.url, live_urls=list(live), live_pages=live_pages,
                   dest={"url": dest.url, "title": dest.title, "topic": dest.topic, "h1": " | ".join(dest.h1s or []),
                         "search": dest.rm_focus_keyword or dest.suggested_focus_query},
                   already_linked=dest.url in {l.get("url") for l in (src.internal_links or [])},
                   lessons=active_for(site, Fix.INTERNAL_LINK))
        out = ai_fix.propose(Fix.INTERNAL_LINK, ctx)
        phrase = out["value"].strip().strip('"\'')
        if phrase.upper() == "NONE":
            continue
        checks = validate(Fix.INTERNAL_LINK, phrase, ctx)
        if failures(checks):
            out = ai_fix.propose(Fix.INTERNAL_LINK, ctx, feedback=[f"{c['check']}: {c['note']}".strip(": ") for c in failures(checks)])
            phrase = out["value"].strip().strip('"\'')
            if phrase.upper() == "NONE":
                continue
            checks = validate(Fix.INTERNAL_LINK, phrase, ctx)
        fix = Fix(site=site, page=src, kind=Fix.INTERNAL_LINK, target=dest.url[:1000], old_value="", new_value=phrase,
                  rationale=out.get("rationale", ""), rules=[r for r in out.get("rules_cited", []) if r],
                  confidence=float(out.get("confidence") or 0), validation=checks, source_issue=source_issue,
                  lessons_used=[l.id for l in ctx["lessons"]])
        if failures(checks):
            fix.status, fix.decided_by = Fix.REJECTED, "checks"
            fix.reviewer_notes = "Failed automated checks: " + "; ".join(c["check"] for c in failures(checks))
        else:
            verdict = ai_fix.review(Fix.INTERNAL_LINK, ctx, "", f'Link "{phrase}" to {dest.url}', fix.rationale, fix.rules, checks)
            fix.reviewer_verdict = verdict.get("decision", "")
            fix.reviewer_notes = verdict.get("reason", "") + ("\n" + "\n".join(verdict.get("concerns", [])) if verdict.get("concerns") else "")
            if fix.reviewer_verdict != "approve":
                fix.status, fix.decided_by = Fix.REJECTED, "reviewer"
        return _finish_fix(fix, src, Fix.INTERNAL_LINK, "")
    return None


def _open_link_fix(site, dest_url, asked=False):
    recent = timezone.now() - timedelta(days=CHURN_DAYS)
    qs = Fix.objects.filter(site=site, kind=Fix.INTERNAL_LINK, target=dest_url)
    return (qs.filter(status__in=Fix.OPEN).exists() or qs.filter(status=Fix.VERIFIED, applied_at__gte=recent).exists()
            or _turned_down(qs, asked))


def _nothing_fits(site, page, kind, target, old, source):
    """Remember that no good fix was found, so the issue can say so and the next run doesn't pay to ask again."""
    note = {Fix.LINK: "No page on this site is a clear replacement. Pick one, or type REMOVE to take the link off.",
            Fix.REDIRECT: "No live page is a clear match. Pick one yourself.",
            Fix.INTERNAL_LINK: "No page mentions this topic in words that could become a link. Add a sentence about it somewhere first.",
            **technical.NOTHING}.get(kind, "Nothing suitable was found.")
    fix = Fix(site=site, page=page, kind=kind, target=target, old_value=old or "", new_value="", source_issue=source,
              status=Fix.REJECTED, decided_by="checks", decided_at=timezone.now(), reviewer_notes=note,
              validation=[{"check": "A suitable fix was found", "ok": False, "hard": True, "note": note}])
    fix.save()


def generate_fixes(site, limit=None, asked=False):
    """Write fixes for a site's issues. `asked`: a person pressed the button, so pages edited lately are included and
    drafts that failed before get another try. Returns "more" when the limit stopped it before the end."""
    ai_on = ai.ai_enabled()
    limit = limit or conf.get("FIX_MAX_PER_RUN")
    others = list(site.pages.filter(status_code=200).only("id", "title", "meta_description"))
    live_pages = [(p.url, p.title[:80]) for p in site.pages.filter(status_code=200, redirect_to="") if not p.is_noindex]
    created, turned_down, errors, last_error, more = 0, 0, 0, None, False
    for page, kind, target, old, source in list(candidates(site, asked)):
        if created >= limit or created + turned_down >= limit * 2:  # drafts that fail cost money too, so they have a cap of their own
            more = True
            break
        if not ai_on and kind not in NO_AI:
            continue
        if kind == Fix.INTERNAL_LINK:
            if _open_link_fix(site, page.url, asked):
                continue
        elif _has_open_or_recent(page, kind, target, asked):
            continue
        try:
            fix = propose_one(site, page, kind, target, old, source, others, live_pages)
            if fix is None and kind in (Fix.LINK, Fix.REDIRECT, Fix.INTERNAL_LINK, *Fix.TECHNICAL):
                _nothing_fits(site, page, kind, page.url[:1000] if kind == Fix.INTERNAL_LINK else target, old, source)
            if fix and fix.status == Fix.PROPOSED:
                created += 1
            else:
                turned_down += 1
        except Exception as exc:
            errors += 1
            last_error = exc
            log.warning("Fix proposal failed for %s %s: %s", page.url, kind, exc)
            if errors >= 5 or ai.is_fatal(exc):
                break
    summary = (f"Wrote {created} new fix{'es' if created != 1 else ''}" + (f", {turned_down} didn't pass" if turned_down else "")
               + (f", {errors} hit an error" if errors else "") + ".")
    if not ai_on:
        _finish(site, summary + " AI is off, so only technical fixes were made.", ai.AIUnavailable("off"))
        return {"created": created, "errors": errors, "skipped": "AI is off", "more": more}
    _finish(site, summary, last_error if errors else None)
    return {"created": created, "errors": errors, "more": more}


def _finish(site, summary, error=None):
    site.fixes_run_at, site.fixes_run_summary = timezone.now(), summary[:300]
    site.save(update_fields=["fixes_run_at", "fixes_run_summary"])
    if error is not None:
        ai.record_error(site, error)
    else:
        ai.clear_error(site)
