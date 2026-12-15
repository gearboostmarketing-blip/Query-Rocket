import hashlib
import hmac
import json
import time
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core import security
from core.crypto import decrypt
from core.models import Site
from core.views_settings import staff_required

from . import ingest, push, sources
from .models import Collector, Event, Person, Visitor

RATE_PER_MINUTE = 1500  # events per site per minute; a busy small-business site stays far below this


# ------------------------------------------------------------------ receiving events from the plugin

def _verify(site, request):
    conn = getattr(site, "connector", None)
    secret = decrypt(conn.secret_enc) if conn and conn.secret_enc else ""
    ts = request.headers.get("X-QR-Timestamp", "")
    sig = request.headers.get("X-QR-Signature", "")
    if not secret or not ts.isdigit() or abs(time.time() - int(ts)) > 300:
        return False
    expected = hmac.new(secret.encode(), f"{ts}\n".encode() + hashlib.sha256(request.body).hexdigest().encode(),
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


@csrf_exempt
@require_POST
def collect(request):
    """Events from a client site's WordPress plugin. Signed with the site's connector secret."""
    if len(request.body) > ingest.MAX_BODY:
        return HttpResponse("too big", status=413)
    sid = request.headers.get("X-QR-Site", "")
    site = Site.objects.select_related("client", "connector").filter(id=int(sid) if sid.isdigit() else 0).first()
    if not site or not _verify(site, request):
        return HttpResponse("bad signature", status=401)
    col = Collector.objects.filter(site=site, enabled=True).first()
    if not col:
        return HttpResponse("collection is off", status=403)
    key = f"qr-collect-{site.id}-{int(time.time() // 60)}"
    n = cache.get_or_set(key, 0, 120)
    if n > RATE_PER_MINUTE:
        return HttpResponse("slow down", status=429)
    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse("bad json", status=400)
    if not isinstance(payload, dict):
        return HttpResponse("bad json", status=400)
    kept = ingest.ingest(site, payload)
    try:
        cache.incr(key, max(kept, 1))
    except ValueError:
        pass
    if kept:
        Collector.objects.filter(id=col.id).update(last_event_at=timezone.now())
    return JsonResponse({"kept": kept})


# ------------------------------------------------------------------ pages (Data area)

def _client_site(site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    return site.client_main, site.client


def _days(request):
    try:
        d = int(request.GET.get("days", 30))
    except ValueError:
        d = 30
    return d if d in (7, 30, 90, 365) else 30


@login_required
def overview(request, site_id):
    site, client = _client_site(site_id)
    days = _days(request)
    since = timezone.now() - timedelta(days=days)
    ev = Event.objects.filter(client=client, ts__gte=since) if client else Event.objects.none()
    views = ev.filter(kind=Event.PAGEVIEW)
    visitors = views.values("visitor").distinct().count()
    sessions = views.exclude(session="").values("session").distinct().count()
    conv = ev.filter(kind__in=Event.CONVERSIONS)
    conv_by_kind = {r["kind"]: r["n"] for r in conv.values("kind").annotate(n=Count("id"))}
    revenue = ev.filter(kind=Event.ORDER).aggregate(v=Sum("value_cents"))["v"] or 0

    # Sources: by the visit's own source (page views that start a visit carry it).
    by_medium = {}
    for r in views.exclude(medium="").values("medium").annotate(n=Count("session", distinct=True)):
        by_medium[r["medium"]] = by_medium.get(r["medium"], 0) + r["n"]
    total_src = sum(by_medium.values()) or 1
    mediums = sorted(({"medium": m, "label": sources.MEDIUM_LABELS.get(m, m.title()), "n": n, "pct": round(100 * n / total_src)}
                      for m, n in by_medium.items()), key=lambda x: -x["n"])
    ai = list(views.filter(medium="ai").values("source").annotate(n=Count("session", distinct=True)).order_by("-n")[:6])
    # Conversions credited to the source of the visitor's first visit (first touch).
    conv_src = list(conv.exclude(visitor=None).values("visitor__first_medium").annotate(n=Count("id")).order_by("-n")[:8])
    for r in conv_src:
        r["label"] = sources.MEDIUM_LABELS.get(r["visitor__first_medium"], r["visitor__first_medium"] or "Unknown")
    pages = list(views.values("path").annotate(n=Count("id")).order_by("-n")[:10])
    people_new = Person.objects.filter(client=client, created_at__gte=since).count() if client else 0
    collectors = Collector.objects.filter(site__client=client).select_related("site") if client else []
    return render(request, "data/overview.html", {
        "site": site, "client": client, "days": days, "visitors": visitors, "sessions": sessions,
        "conversions": sum(conv_by_kind.values()), "conv_by_kind": [(dict(Event.KINDS)[k], n) for k, n in conv_by_kind.items()],
        "revenue": revenue, "mediums": mediums, "ai": ai, "conv_src": conv_src, "pages": pages, "people_new": people_new,
        "collectors": collectors, "any_on": any(c.enabled for c in collectors),
    })


@login_required
def people(request, site_id):
    site, client = _client_site(site_id)
    q = (request.GET.get("q") or "").strip()
    qs = Person.objects.filter(client=client) if client else Person.objects.none()
    if q:
        eh = ingest.email_hash(q)
        ph = ingest.phone_hash(q)
        qs = qs.filter(Q(name__icontains=q) | Q(email_hash=eh or "-") | Q(phone_hash=ph or "-"))
    qs = qs.annotate(n_events=Count("events"), n_conv=Count("events", filter=Q(events__kind__in=Event.CONVERSIONS)))[:200]
    return render(request, "data/people.html", {"site": site, "client": client, "people": qs, "q": q})


@login_required
def person(request, person_id):
    p = get_object_or_404(Person.objects.select_related("client"), id=person_id)
    site = p.client.main
    if request.method == "POST" and request.POST.get("do") == "forget":
        if not request.user.is_staff:
            return HttpResponse(status=403)
        name = str(p)
        ingest.forget(p)
        security.action(request, f"Data: erased a person for {p.client.name}")
        messages.success(request, f"Erased {name} and their activity.")
        return redirect("data:people", site_id=site.id)
    if request.GET.get("export") == "1":
        data = {"name": p.name, "email": p.email, "phone": p.phone, "first_seen": p.first_seen.isoformat(),
                "events": [{"when": e.ts.isoformat(), "what": e.get_kind_display(), "page": e.path, "source": e.source}
                           for e in p.events.order_by("ts")]}
        resp = JsonResponse(data, json_dumps_params={"indent": 2})
        resp["Content-Disposition"] = f'attachment; filename="person-{p.id}.json"'
        return resp
    events = list(p.events.select_related("site").order_by("-ts")[:300])
    # Group into visits (sessions) for a readable journey.
    visits, cur = [], None
    for e in reversed(events):
        key = e.session or e.ts.strftime("%Y%m%d%H")
        if not cur or cur["key"] != key:
            cur = {"key": key, "start": e.ts, "source": "", "events": []}
            visits.append(cur)
        if e.kind == Event.PAGEVIEW and not cur["source"] and e.medium:
            cur["source"] = f"{sources.MEDIUM_LABELS.get(e.medium, e.medium)} · {e.source}" if e.source not in ("direct", "") else "Direct"
        cur["events"].append(e)
    visits.reverse()
    return render(request, "data/person.html", {"site": site, "client": p.client, "p": p, "visits": visits,
                                                "first_label": sources.MEDIUM_LABELS.get(p.first_medium, p.first_medium)})


@login_required
@staff_required
def setup(request, site_id):
    site, client = _client_site(site_id)
    sites = list(client.sites.select_related("connector").order_by("id")) if client else [site]
    if request.method == "POST":
        target = get_object_or_404(Site, id=request.POST.get("site"), client=client)
        col, _ = Collector.objects.get_or_create(site=target)
        do = request.POST.get("do")
        if do in ("on", "save"):
            mode = request.POST.get("consent_mode")
            if mode in dict(Collector.CONSENT):
                col.consent_mode = mode
            col.enabled = True if do == "on" else col.enabled
        elif do == "off":
            col.enabled = False
        col.hub_url = request.build_absolute_uri("/").rstrip("/")
        col.save()
        err = push.push(col)
        security.action(request, f"Data: collection {'on' if col.enabled else 'off'} for {target.domain} ({col.consent_mode})")
        if err:
            messages.error(request, f"Saved here, but the site didn't take it: {err}")
        else:
            messages.success(request, f"Collection is {'on' if col.enabled else 'off'} for {target.domain}.")
        return redirect("data:setup", site_id=site.id)
    rows = []
    for s in sites:
        col = Collector.objects.filter(site=s).first()
        conn = getattr(s, "connector", None)
        rows.append({"site": s, "col": col, "connected": bool(conn and conn.is_connected),
                     "plugin_ok": push.plugin_supports(s), "plugin_version": conn.plugin_version if conn else ""})
    return render(request, "data/setup.html", {"site": site, "client": client, "rows": rows,
                                               "modes": Collector.CONSENT, "need": push.PLUGIN_MIN})


# ------------------------------------------------------------------ the dashboard: every source in one place

CHANNELS = [("organic", "Search"), ("ai", "AI answers"), ("cpc", "Paid search"), ("social", "Social"), ("email", "Email"),
            ("referral", "Other sites"), ("direct", "Direct"), ("gbp", "Google Business Profile"), ("print", "Print and signs")]
TILES = [("seo", "clicks"), ("local", "views"), ("web", "visitors"), ("web", "actions"), ("calls", "calls"),
         ("local", "calls"), ("crm", "leads"), ("crm", "won_value_cents"), ("web", "sales_cents"), ("aieo", "score"),
         ("local", "reviews"), ("email", "sent"), ("email", "clicked"), ("email", "subscribers_new"), ("social", "posts")]


def _spark(values, w=120, h=28):
    if not values or max(values) == min(values) == 0:
        return ""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    step = w / max(1, len(values) - 1)
    pts = " ".join(f"{i * step:.1f},{h - 2 - (v - lo) / span * (h - 4):.1f}" for i, v in enumerate(values))
    return f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" aria-hidden="true"><polyline fill="none" stroke="currentColor" stroke-width="1.5" points="{pts}"/></svg>'


@login_required
def dashboard(request, site_id):
    from . import metrics
    site, client = _client_site(site_id)
    if request.method == "POST" and request.user.is_staff:
        today = timezone.localdate()
        for i in range(1, 36):
            metrics.rollup(client, today - timedelta(days=i))
        metrics.rollup(client, today)
        messages.success(request, "Numbers refreshed for the last 35 days.")
        return redirect("data:dashboard", site_id=site.id)
    days = _days(request)
    end = timezone.localdate()
    start = end - timedelta(days=days - 1)
    p_end, p_start = start - timedelta(days=1), start - timedelta(days=days)
    tiles = []
    for source, metric in TILES:
        now = metrics.total(client, source, metric, start, end)
        if now is None:
            continue
        before = metrics.total(client, source, metric, p_start, p_end)
        ser = metrics.series(client, source, metric, start, end)
        values = [ser.get(start + timedelta(days=i), 0) for i in range(days)]
        change = round(100 * (now - before) / before) if before else None
        tiles.append({"label": metrics.LABELS.get((source, metric), metric), "now": now, "before": before, "change": change,
                      "money": metric in metrics.MONEY, "avg": metric in metrics.AVERAGED, "spark": _spark(values)})
    visits = metrics.by_dim(client, "web", "visits", start, end)
    actions = metrics.by_dim(client, "web", "actions", start, end)
    leads_ = metrics.by_dim(client, "crm", "leads", start, end)
    won = metrics.by_dim(client, "crm", "won_value_cents", start, end)
    calls_ = metrics.by_dim(client, "calls", "calls", start, end)
    rows = []
    for key, label in CHANNELS:
        r = {"label": label, "visits": visits.get(key, 0), "actions": actions.get(key, 0), "leads": leads_.get(key, 0),
             "calls": calls_.get(key, 0), "won": won.get(key, 0)}
        if any(v for k, v in r.items() if k != "label"):
            rows.append(r)
    rows.sort(key=lambda r: (-r["won"], -r["leads"], -r["visits"]))
    from .models import Metric
    have = Metric.objects.filter(client=client).exists()
    return render(request, "data/dashboard.html", {"site": site, "client": client, "days": days, "tiles": tiles, "rows": rows,
                                                   "have": have, "start": start, "end": end})


@login_required
def export_metrics(request, site_id):
    import csv
    from .models import Metric
    site, client = _client_site(site_id)
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{site.domain}-metrics.csv"'
    w = csv.writer(resp)
    w.writerow(["date", "source", "metric", "breakdown", "value"])
    for m in Metric.objects.filter(client=client).order_by("date", "source", "metric", "dim").iterator():
        w.writerow([m.date.isoformat(), m.source, m.metric, m.dim, m.value])
    return resp
