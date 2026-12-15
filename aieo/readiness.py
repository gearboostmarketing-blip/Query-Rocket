"""Agent readiness: can an AI agent (ChatGPT agent, Perplexity Comet, Claude in Chrome, Gemini) read and use the site?

Agents read pages through the accessibility tree, the same structure screen readers use, so most of this is about
plain, labelled, machine-readable pages. Checked on the homepage, the contact page and a few service or product pages.
"""
import json
import re

import httpx
from bs4 import BeautifulSoup
from django.conf import settings

from core import crawler
from core.models import Page

from .models import ReadinessCheck

CAPTCHA = re.compile(r"recaptcha|hcaptcha|turnstile|captcha", re.I)
PRICE = re.compile(r"(\$\s?\d[\d,]*(\.\d\d)?)|(\d+\s?(dollars|usd))", re.I)
HOURS = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?\s*[-–:]|\b\d{1,2}(:\d\d)?\s?(am|pm)\b", re.I)


def _pages(site):
    pages = list(Page.objects.filter(site=site, status_code=200, page_type="home")[:1])
    pages += list(Page.objects.filter(site=site, status_code=200, page_type="contact")[:1])
    pages += list(Page.objects.filter(site=site, status_code=200, page_type__in=("service", "service_location", "product"))[:3])
    urls = [p.url for p in pages] or [site.url]
    seen, out = set(), []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _fetch(url):
    with httpx.Client(timeout=20, transport=crawler.TRANSPORT or crawler.SafeTransport(), follow_redirects=True,
                      headers={"User-Agent": settings.CRAWL_USER_AGENT}) as h:
        r = h.get(url)
    return r.text if r.status_code == 200 else ""


def _label_for(soup, el):
    if el.get("aria-label") or el.get("aria-labelledby") or el.get("title"):
        return True
    if el.get("id") and soup.find("label", attrs={"for": el["id"]}):
        return True
    return el.find_parent("label") is not None


def analyze(pages_html, tech):
    """pages_html: [(url, html)]. Returns the check results."""
    forms = unlabeled = no_auto = captcha = fake_buttons = 0
    jsonld_types, text_all = set(), ""
    for url, html in pages_html:
        soup = BeautifulSoup(html, "lxml")
        for s in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(s.string or "")
            except (ValueError, TypeError):
                continue
            stack = data if isinstance(data, list) else [data]
            while stack:
                d = stack.pop()
                if isinstance(d, dict):
                    t = d.get("@type")
                    jsonld_types.update(t if isinstance(t, list) else [t] if t else [])
                    stack.extend(v for v in d.values() if isinstance(v, (dict, list)))
                elif isinstance(d, list):
                    stack.extend(d)
        for f in soup.find_all("form"):
            if f.find("input", attrs={"type": "password"}) or f.get("role") == "search":
                continue
            forms += 1
            if CAPTCHA.search(str(f)):
                captcha += 1
            for el in f.find_all(["input", "textarea", "select"]):
                t = (el.get("type") or "text").lower()
                if t in ("hidden", "submit", "button", "image", "reset"):
                    continue
                if not _label_for(soup, el) and not el.get("placeholder"):
                    unlabeled += 1
                if t in ("email", "tel") and not el.get("autocomplete"):
                    no_auto += 1
        for el in soup.find_all(["div", "span"], attrs={"onclick": True}):
            if el.get("role") != "button":
                fake_buttons += 1
        for bad in soup(["script", "style", "noscript"]):
            bad.decompose()
        text_all += " " + soup.get_text(" ", strip=True)
    types = {str(t) for t in jsonld_types}
    local = any(t in types for t in ("LocalBusiness", "Organization", "Store", "AutoRepair", "HomeAndConstructionBusiness",
                                     "Restaurant", "Bakery", "Plumber", "Electrician", "RoofingContractor", "GeneralContractor")) \
        or any(t.endswith(("Business", "Store", "Contractor", "Repair", "Service")) for t in types)
    results = [
        {"key": "ai_access", "label": "AI search engines can read the site", "ok": not (tech or {}).get("ai_bots_blocked"),
         "detail": "Blocked: " + ", ".join((tech or {}).get("ai_bots_blocked", [])[:4]) if (tech or {}).get("ai_bots_blocked") else "Nothing blocked in robots.txt",
         "fix": "Allow OAI-SearchBot, ChatGPT-User, Claude-SearchBot and PerplexityBot in robots.txt."},
        {"key": "business_schema", "label": "Business details in structured data", "ok": local,
         "detail": ", ".join(sorted(types)[:6]) or "No structured data found",
         "fix": "Add LocalBusiness (or the right subtype) schema with name, address, phone, hours and area served."},
        {"key": "phone_text", "label": "Phone number readable as text", "ok": bool((tech or {}).get("phone_in_text") or re.search(r"\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}", text_all)),
         "detail": "", "fix": "Show the phone number as text (not only in an image or a button icon)."},
        {"key": "hours_text", "label": "Opening hours readable as text", "ok": bool(HOURS.search(text_all)) or "openingHours" in str(jsonld_types),
         "detail": "", "fix": "List opening hours as text on the homepage or contact page, and in the schema."},
        {"key": "prices", "label": "Prices or price ranges stated", "ok": bool(PRICE.search(text_all)),
         "detail": "", "fix": "Give prices or 'from' ranges for main services or products. Agents compare on price and skip sites that hide it."},
        {"key": "labels", "label": "Form fields are labelled", "ok": forms > 0 and unlabeled == 0,
         "detail": f"{unlabeled} unlabelled field{'s' if unlabeled != 1 else ''} in {forms} form{'s' if forms != 1 else ''}" if forms else "No contact or quote form found",
         "fix": "Give every field a visible <label> (or aria-label) so agents know what to type where."},
        {"key": "autocomplete", "label": "Email and phone fields say what they are", "ok": forms > 0 and no_auto == 0,
         "detail": f"{no_auto} field{'s' if no_auto != 1 else ''} without autocomplete" if no_auto else "",
         "fix": "Add autocomplete=\"email\" and autocomplete=\"tel\" to those fields."},
        {"key": "captcha", "label": "No puzzle in the way of a simple enquiry", "ok": captcha == 0,
         "detail": f"CAPTCHA on {captcha} form{'s' if captcha != 1 else ''}" if captcha else "",
         "fix": "Prefer invisible spam protection (honeypot, Turnstile managed) on contact forms; puzzles stop agents and some people."},
        {"key": "buttons", "label": "Buttons are real buttons", "ok": fake_buttons == 0,
         "detail": f"{fake_buttons} clickable div{'s' if fake_buttons != 1 else ''} without a button role" if fake_buttons else "",
         "fix": "Use <button> or <a> for anything clickable."},
        {"key": "llms", "label": "llms.txt summary in place", "ok": bool((tech or {}).get("llms_txt")),
         "detail": "Optional: engines are still adopting it", "fix": "Publish /llms.txt with a short description and key pages."},
    ]
    return results


def run_check(site):
    check = ReadinessCheck(site=site)
    pages = []
    for url in _pages(site):
        try:
            html = _fetch(url)
        except httpx.HTTPError:
            html = ""
        if html:
            pages.append((url, html))
    if not pages:
        check.error = "Couldn't load the site's pages."
        check.save()
        return check
    check.results = analyze(pages, site.tech)
    weights = {"ai_access": 3, "business_schema": 2, "labels": 2, "llms": 0.5}
    total = sum(weights.get(r["key"], 1) for r in check.results)
    got = sum(weights.get(r["key"], 1) for r in check.results if r["ok"])
    check.score = round(100 * got / total)
    check.save()
    return check
