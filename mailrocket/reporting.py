"""Campaign reports: honest numbers (Apple's automatic opens counted apart), what people clicked, when, and on what."""
import re
from collections import Counter, OrderedDict
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .models import Campaign, Click, Send, Subscription


def mail_app(ua):
    """(mail app, device, machine open?) from the user agent of an open or click."""
    ua = (ua or "").strip()
    if ua == "Mozilla/5.0":
        # Apple Mail Privacy Protection loads every email on Apple's servers: an "open" nobody did.
        return "Apple Mail", "Unknown", True
    if not ua:
        return "", "", False
    low = ua.lower()
    if "googleimageproxy" in low or "ggpht" in low:
        return "Gmail", "Webmail", False
    if "yahoomailproxy" in low:
        return "Yahoo Mail", "Webmail", False
    if "outlook-ios" in low or "outlook-android" in low:
        return "Outlook", "Phone", False
    if "microsoft outlook" in low or "ms-office" in low or "microsoft office" in low:
        return "Outlook", "Computer", False
    if "thunderbird" in low:
        return "Thunderbird", "Computer", False
    if "iphone" in low or "ipad" in low:
        app = "Gmail" if "gmail" in low else "Apple Mail"
        return app, "Phone" if "iphone" in low else "Tablet", False
    if "android" in low:
        return "Gmail" if "gmail" in low else "Android mail", "Phone", False
    if "macintosh" in low and "applewebkit" in low and "safari" not in low:
        return "Apple Mail", "Computer", False
    if any(b in low for b in ("chrome", "safari", "firefox", "edg/")):
        return "Webmail", "Computer", False
    return "Other", "Unknown", False


def _pct(a, b):
    return round(100 * a / b, 1) if b else 0


def summary(qs):
    agg = qs.aggregate(
        sent=Count("id", filter=~Q(sent_at=None)), delivered=Count("id", filter=Q(delivered=True)),
        opened=Count("id", filter=~Q(opened_at=None)), real=Count("id", filter=~Q(opened_at=None) & (Q(machine_open=False) | ~Q(clicked_at=None))),
        clicked=Count("id", filter=~Q(clicked_at=None)), bounced=Count("id", filter=Q(bounced=True)), spam=Count("id", filter=Q(complained=True)))
    s = agg["sent"]
    agg.update(delivered_pct=_pct(agg["delivered"], s), open_pct=_pct(agg["opened"], s), real_open_pct=_pct(agg["real"], s),
               click_pct=_pct(agg["clicked"], s), ctor=_pct(agg["clicked"], agg["real"] or agg["opened"]), bounce_pct=_pct(agg["bounced"], s),
               spam_pct=_pct(agg["spam"], s))
    return agg


def campaign(c):
    qs = Send.objects.filter(campaign=c)
    out = summary(qs)
    start = c.sent_at or qs.exclude(sent_at=None).order_by("sent_at").values_list("sent_at", flat=True).first()
    unsub = Subscription.objects.filter(client=c.client, status=Subscription.UNSUBSCRIBED, person__email_sends__campaign=c)
    if start:
        unsub = unsub.filter(changed_at__gte=start - timedelta(hours=1))
    out["unsubscribed"] = unsub.distinct().count()
    out["unsub_pct"] = _pct(out["unsubscribed"], out["sent"])

    # Activity over the first 48 hours, by hour.
    hours = []
    if start:
        opens = Counter(int((t - start).total_seconds() // 3600) for t in qs.exclude(opened_at=None).values_list("opened_at", flat=True))
        clicks = Counter(int((t - start).total_seconds() // 3600) for t in Click.objects.filter(send__campaign=c).values_list("at", flat=True))
        for h in range(48):
            hours.append({"h": h, "opens": opens.get(h, 0), "clicks": clicks.get(h, 0), "at": start + timedelta(hours=h)})
    out["hours"] = hours
    out["peak"] = max(hours, key=lambda x: x["opens"] + x["clicks"]) if hours and any(x["opens"] or x["clicks"] for x in hours) else None

    # Mail apps and devices (of people who opened, machine opens apart).
    out["apps"] = Counter(qs.exclude(opened_at=None).exclude(mail_app="").values_list("mail_app", flat=True)).most_common(6)
    out["devices"] = Counter(qs.exclude(opened_at=None).exclude(device="").values_list("device", flat=True)).most_common(4)
    out["machine"] = qs.filter(machine_open=True, clicked_at=None).exclude(opened_at=None).count()

    # Links, by people who clicked them.
    out["links"] = list(Click.objects.filter(send__campaign=c).values("url").annotate(people=Count("send", distinct=True), clicks=Count("id"))
                        .order_by("-people")[:25])
    for l in out["links"]:
        l["pct"] = _pct(l["people"], out["sent"])

    # Against this client's last 10 campaigns.
    prev = Campaign.objects.filter(client=c.client, status=Campaign.SENT).exclude(id=c.id).order_by("-sent_at")[:10]
    if prev:
        base = summary(Send.objects.filter(campaign__in=list(prev)))
        out["compare"] = {"open": round(out["real_open_pct"] - base["real_open_pct"], 1), "click": round(out["click_pct"] - base["click_pct"], 1),
                          "n": len(prev), "base_open": base["real_open_pct"], "base_click": base["click_pct"]}
    return out


def recipients(c, show="all"):
    qs = Send.objects.filter(campaign=c).exclude(sent_at=None).select_related("person").order_by("-clicked_at", "-opened_at", "person__name")
    if show == "opened":
        qs = qs.exclude(opened_at=None)
    elif show == "clicked":
        qs = qs.exclude(clicked_at=None)
    elif show == "not_opened":
        qs = qs.filter(opened_at=None, bounced=False)
    elif show == "bounced":
        qs = qs.filter(bounced=True)
    elif show == "spam":
        qs = qs.filter(complained=True)
    elif show.startswith("link:"):
        qs = qs.filter(clicks__url=show[5:]).distinct()
    return qs


def click_map(html, links, sent):
    """The email with a small badge on every link showing how many people clicked it."""
    by = {l["url"]: l for l in links}

    def mark(m):
        tag, href = m.group(0), m.group(1)
        l = by.get(href.replace("&amp;", "&"))
        if not l:
            return tag + '<span class="qr-cm qr-cm-0">0</span>' if href.startswith("http") else tag
        return tag + f'<span class="qr-cm">{l["people"]} · {_pct(l["people"], sent):g}%</span>'
    style = ('<style>.qr-cm{display:inline-block;margin:0 4px;padding:1px 6px;border-radius:9px;background:#ffd84d;color:#1a1a1a !important;box-shadow:0 0 0 2px #1a1a1a;'
             'font:600 11px/1.5 -apple-system,Arial,sans-serif;text-decoration:none !important;vertical-align:middle}.qr-cm-0{background:#bbb}</style>')
    html = re.sub(r'<a\b[^>]*href="([^"]+)"[^>]*>', mark, html)
    return html.replace("</head>", style + "</head>", 1)


def list_growth(client, months=12):
    """Subscribers at the end of each month, with joins and leaves."""
    today = timezone.localdate()
    out = []
    first = today.replace(day=1)
    starts = []
    d = first
    for _ in range(months):
        starts.append(d)
        d = (d - timedelta(days=1)).replace(day=1)
    starts.reverse()
    subs = list(Subscription.objects.filter(client=client).values("consented_at", "status", "changed_at"))
    for s in starts:
        end = (s.replace(day=28) + timedelta(days=4)).replace(day=1)
        joined = sum(1 for x in subs if s <= timezone.localtime(x["consented_at"]).date() < end)
        left = sum(1 for x in subs if x["status"] != "subscribed" and s <= timezone.localtime(x["changed_at"]).date() < end)
        total = sum(1 for x in subs if timezone.localtime(x["consented_at"]).date() < end and
                    (x["status"] == "subscribed" or timezone.localtime(x["changed_at"]).date() >= end))
        out.append({"month": s, "joined": joined, "left": left, "total": total})
    return out
