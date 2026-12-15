"""Operator console: is the Query Rocket server healthy?

The worker takes a reading every 5 minutes (collect_health). That reading doubles as a heartbeat: if no new
reading shows up, the worker or the scheduler (beat) has stopped. The health page adds live checks on top.
Everything here reads; nothing changes a client site.
"""
import os
import shutil
import socket
import ssl
import time
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

OK, WARN, BAD, INFO = "ok", "warn", "bad", "info"


# ---------------------------------------------------------------- host numbers (container sees the droplet's)

def _cpu_times():
    with open("/proc/stat") as f:
        parts = [int(x) for x in f.readline().split()[1:]]
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
    return idle, sum(parts[:8])


def cpu_pct(wait=0.5):
    try:
        i1, t1 = _cpu_times()
        time.sleep(wait)
        i2, t2 = _cpu_times()
        return round(100 * (1 - (i2 - i1) / (t2 - t1)), 1) if t2 > t1 else None
    except Exception:
        return None


def memory():
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) * 1024
        total, avail = info["MemTotal"], info.get("MemAvailable", info.get("MemFree", 0))
        swap_t, swap_f = info.get("SwapTotal", 0), info.get("SwapFree", 0)
        return {"total": total, "available": avail, "pct": round(100 * (1 - avail / total), 1),
                "swap_pct": round(100 * (1 - swap_f / swap_t), 1) if swap_t else None}
    except Exception:
        return None


def disk(path="/"):
    try:
        u = shutil.disk_usage(path)
        return {"total": u.total, "free": u.free, "pct": round(100 * u.used / u.total, 1)}
    except Exception:
        return None


def load():
    try:
        l1, l5, l15 = os.getloadavg()
        return {"l1": round(l1, 2), "l5": round(l5, 2), "l15": round(l15, 2), "cores": os.cpu_count() or 1}
    except Exception:
        return None


def host_uptime_s():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except Exception:
        return None


# ---------------------------------------------------------------- services

def database():
    out = {"vendor": connection.vendor, "ok": False}
    t = time.monotonic()
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
            out["ok"] = True
            out["ms"] = round((time.monotonic() - t) * 1000)
            if connection.vendor == "postgresql":
                c.execute("SELECT pg_database_size(current_database())")
                out["bytes"] = c.fetchone()[0]
                c.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
                out["connections"] = c.fetchone()[0]
                c.execute("SELECT current_setting('max_connections')::int")
                out["max_connections"] = c.fetchone()[0]
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    try:
        from django.db.migrations.executor import MigrationExecutor
        ex = MigrationExecutor(connection)
        out["pending_migrations"] = len(ex.migration_plan(ex.loader.graph.leaf_nodes()))
    except Exception:
        out["pending_migrations"] = None
    return out


def redis_info():
    url = getattr(settings, "REDIS_URL", "")
    if not url:
        return {"configured": False}
    out = {"configured": True, "ok": False}
    try:
        import redis
        r = redis.Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)
        t = time.monotonic()
        r.ping()
        out["ms"] = round((time.monotonic() - t) * 1000)
        mem = r.info("memory")
        out["used"] = mem.get("used_memory")
        out["max"] = mem.get("maxmemory") or None
        out["queue"] = r.llen("celery")
        out["ok"] = True
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    return out


def ssl_days_left(host):
    """Days until the HTTPS certificate expires (cached an hour; reads expired certs too)."""
    if not host or host in ("localhost", "127.0.0.1"):
        return None
    key = f"qr-ssl-days:{host}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=6) as sock, ctx.wrap_socket(sock, server_hostname=host) as s:
            cert = s.getpeercert()
        days = round((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) / 86400, 1)
    except ssl.SSLCertVerificationError:
        days = -1.0
    except Exception:
        return None
    cache.set(key, days, 3600)
    return days


def public_check():
    """Load /healthz over the internet, the way a visitor would. (None, None) when no DOMAIN is set."""
    domain = getattr(settings, "DOMAIN", "")
    if not domain:
        return None, None
    import httpx
    t = time.monotonic()
    try:
        r = httpx.get(f"https://{domain}/healthz", timeout=10, follow_redirects=False)
        return r.status_code == 200, round((time.monotonic() - t) * 1000)
    except Exception:
        return False, None


# ---------------------------------------------------------------- the 5-minute reading

def collect():
    from .models import HealthSample, SecurityEvent
    up, ms = public_check()
    mem, dsk, ld = memory(), disk(), load()
    db, rd = database(), redis_info()
    sample = HealthSample.objects.create(
        up=True if up is None else up, response_ms=ms, cpu_pct=cpu_pct(),
        mem_pct=mem and mem["pct"], disk_pct=dsk and dsk["pct"], load1=ld and ld["l1"],
        queue_len=rd.get("queue"), db_bytes=db.get("bytes"))
    now = timezone.now()
    HealthSample.objects.filter(taken_at__lt=now - timedelta(days=35)).delete()
    SecurityEvent.objects.filter(at__lt=now - timedelta(days=180)).delete()
    return sample.id


# ---------------------------------------------------------------- the page

def _check(level, title, detail="", key=""):
    return {"level": level, "title": title, "detail": detail, "key": key}


def _pct_level(p, warn, bad):
    if p is None:
        return INFO
    return BAD if p >= bad else WARN if p >= warn else OK


def uptime_pct(days):
    from .models import HealthSample
    qs = HealthSample.objects.filter(taken_at__gte=timezone.now() - timedelta(days=days))
    n = qs.count()
    return round(100 * qs.filter(up=True).count() / n, 2) if n else None


def series(field, hours=24, points=96):
    """Readings for a sparkline, oldest first."""
    from .models import HealthSample
    rows = list(HealthSample.objects.filter(taken_at__gte=timezone.now() - timedelta(hours=hours))
                .order_by("taken_at").values_list(field, flat=True))
    rows = [r for r in rows if r is not None]
    if len(rows) > points:
        step = len(rows) / points
        rows = [rows[int(i * step)] for i in range(points)]
    return rows


def sparkline(values, top=None, w=220, h=36):
    """Inline SVG path for a small trend line ('' when there aren't two readings yet)."""
    if len(values) < 2:
        return ""
    hi = top or max(values) or 1
    lo = 0
    pts = []
    for i, v in enumerate(values):
        x = w * i / (len(values) - 1)
        y = h - 2 - (h - 4) * (min(v, hi) - lo) / ((hi - lo) or 1)
        pts.append(f"{x:.1f},{y:.1f}")
    return "M" + " L".join(pts)


def outages(days=30, limit=10):
    """Stretches of failed readings, newest first: [{"start", "end", "minutes"}]."""
    from .models import HealthSample
    rows = list(HealthSample.objects.filter(taken_at__gte=timezone.now() - timedelta(days=days))
                .order_by("taken_at").values_list("taken_at", "up"))
    out, start = [], None
    for at, up in rows:
        if not up and start is None:
            start = at
        elif up and start is not None:
            out.append({"start": start, "end": at, "minutes": round((at - start).total_seconds() / 60)})
            start = None
    if start is not None:
        out.append({"start": start, "end": None, "minutes": round((timezone.now() - start).total_seconds() / 60)})
    return list(reversed(out))[:limit]


def report():
    """Everything the health page shows, plus a list of checks sorted worst first."""
    from .models import CrawlRun, Fix, HealthSample, Site, SiteConnector
    from .plugin_fetch import LATEST_PLUGIN_VERSION, MIN_PLUGIN_VERSION
    now = timezone.now()
    last = HealthSample.objects.first()
    mem, dsk, ld, db, rd = memory(), disk(), load(), database(), redis_info()
    checks = []

    # Worker and scheduler
    eager = getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False)
    if eager:
        checks.append(_check(INFO, "Background jobs run inline", "Local mode without Redis: there is no separate worker to watch."))
    elif not last:
        checks.append(_check(WARN, "No health readings yet", "The worker takes one every 5 minutes. If this stays empty, "
                             "the worker or beat isn't running: docker compose up -d worker beat", "heartbeat"))
    else:
        age = (now - last.taken_at).total_seconds() / 60
        if age > 15:
            checks.append(_check(BAD, "Worker or scheduler has stopped",
                                 f"The last reading was {round(age)} minutes ago. Crawls, fixes and reports won't run. "
                                 "On the server: docker compose up -d worker beat", "heartbeat"))
        else:
            checks.append(_check(OK, "Worker and scheduler running", f"Last reading {max(1, round(age))} min ago.", "heartbeat"))

    # Public site
    if last and last.taken_at > now - timedelta(minutes=15) and not last.up:
        checks.append(_check(BAD, "The public address didn't answer", f"https://{settings.DOMAIN}/healthz failed on the last check.", "up"))
    elif last and last.response_ms and last.response_ms > 2500:
        checks.append(_check(WARN, "Slow to answer", f"The public address took {last.response_ms} ms on the last check.", "up"))

    # Host
    if mem:
        checks.append(_check(_pct_level(mem["pct"], 85, 95), "Memory", f"{mem['pct']}% used"
                             + (f", swap {mem['swap_pct']}% used" if mem.get("swap_pct") else ""), "mem"))
    if dsk:
        checks.append(_check(_pct_level(dsk["pct"], 80, 92), "Disk space", f"{dsk['pct']}% used, {dsk['free'] / 1e9:.1f} GB free"
                             + (". Clear old Docker images: docker system prune -a" if dsk["pct"] >= 80 else ""), "disk"))
    if ld:
        per = ld["l5"] / ld["cores"]
        checks.append(_check(BAD if per >= 2 else WARN if per >= 1 else OK, "Server load",
                             f"{ld['l5']} over 5 min on {ld['cores']} CPU core{'s' if ld['cores'] != 1 else ''}", "load"))

    # Database and Redis
    if not db["ok"]:
        checks.append(_check(BAD, "Database unreachable", db.get("error", ""), "db"))
    else:
        if db.get("pending_migrations"):
            checks.append(_check(BAD, "Database update not applied", f"{db['pending_migrations']} migration(s) waiting. "
                                 "On the server: docker compose exec web python manage.py migrate", "db"))
        if db.get("max_connections") and db["connections"] / db["max_connections"] >= 0.8:
            checks.append(_check(WARN, "Database connections nearly full", f"{db['connections']} of {db['max_connections']}", "db"))
    if rd["configured"]:
        if not rd["ok"]:
            checks.append(_check(BAD, "Redis unreachable", rd.get("error", "") + ". The job queue and sign-in limits need it.", "redis"))
        elif rd.get("queue", 0) > 200:
            checks.append(_check(WARN, "Job queue is backing up", f"{rd['queue']} jobs waiting.", "redis"))

    # HTTPS
    days = ssl_days_left(getattr(settings, "DOMAIN", ""))
    if days is not None:
        checks.append(_check(BAD if days < 7 else WARN if days < 14 else OK, "HTTPS certificate",
                             "Expired or invalid" if days < 0 else f"Renews automatically; {int(days)} days left", "ssl"))

    # App work
    stuck_crawls = CrawlRun.objects.filter(status=CrawlRun.RUNNING, started_at__lt=now - timedelta(hours=3)).select_related("site")
    for c in stuck_crawls[:5]:
        checks.append(_check(WARN, f"Crawl stuck on {c.site.name}", f"Running since {timezone.localtime(c.started_at):%b %-d, %-I:%M %p} ({c.stage or 'no stage'}).", "crawl"))
    failed_crawls = CrawlRun.objects.filter(status=CrawlRun.FAILED, started_at__gte=now - timedelta(days=1)).count()
    if failed_crawls:
        checks.append(_check(WARN, f"{failed_crawls} crawl{'s' if failed_crawls != 1 else ''} failed today", "Open the site to see why.", "crawl"))
    stuck_fixes = Fix.objects.filter(status=Fix.APPLYING, decided_at__lt=now - timedelta(hours=1)).count()
    if stuck_fixes:
        checks.append(_check(WARN, f"{stuck_fixes} fix{'es' if stuck_fixes != 1 else ''} stuck sending", "Query Rocket retries these every hour.", "fix"))
    failed_fixes = Fix.objects.filter(status=Fix.FAILED, decided_at__gte=now - timedelta(days=7)).count()
    if failed_fixes:
        checks.append(_check(WARN, f"{failed_fixes} fix{'es' if failed_fixes != 1 else ''} failed this week", "The Fix queue's Failed tab says why.", "fix"))

    from packaging.version import Version
    for conn in SiteConnector.objects.select_related("site").exclude(secret_enc=""):
        if conn.last_error:
            checks.append(_check(WARN, f"WordPress plugin error on {conn.site.name}", conn.last_error[:200], "plugin"))
        elif conn.last_ok_at and conn.last_ok_at < now - timedelta(days=3):
            checks.append(_check(WARN, f"No word from {conn.site.name}'s plugin", f"Last answered {timezone.localtime(conn.last_ok_at):%b %-d}.", "plugin"))
        try:
            have = Version(conn.plugin_version) if conn.plugin_version else None
        except Exception:
            have = None
        if have and have < Version(MIN_PLUGIN_VERSION):
            checks.append(_check(WARN, f"Old plugin on {conn.site.name}", f"Version {conn.plugin_version}; update to {MIN_PLUGIN_VERSION} or newer.", "plugin"))
        elif have and have < Version(LATEST_PLUGIN_VERSION):
            checks.append(_check(INFO, f"Plugin update for {conn.site.name}", f"Version {conn.plugin_version}; {LATEST_PLUGIN_VERSION} adds forms, chat, booking, "
                                 "the reviews widget and business details. Upload the new zip, then press Test connection.", "plugin"))
    for s in Site.objects.exclude(ai_error="")[:5]:
        checks.append(_check(WARN, f"AI error on {s.name}", s.ai_error[:200], "ai"))

    order = {BAD: 0, WARN: 1, INFO: 2, OK: 3}
    checks.sort(key=lambda c: order[c["level"]])
    worst = checks[0]["level"] if checks else OK
    return {
        "checks": checks, "worst": worst,
        "bad": sum(c["level"] == BAD for c in checks), "warn": sum(c["level"] == WARN for c in checks),
        "last": last, "mem": mem, "disk": dsk, "load": ld, "db": db, "redis": rd, "ssl_days": days,
        "host_uptime_days": (host_uptime_s() or 0) / 86400,
        "uptime": {"d1": uptime_pct(1), "d7": uptime_pct(7), "d30": uptime_pct(30)},
        "spark": {
            "cpu": sparkline(series("cpu_pct"), 100), "mem": sparkline(series("mem_pct"), 100),
            "disk": sparkline(series("disk_pct"), 100), "ms": sparkline(series("response_ms")),
        },
        "outages": outages(),
        "version": os.environ.get("APP_VERSION", "") or _git_sha(),
    }


def _git_sha():
    try:
        head = open(os.path.join(settings.BASE_DIR, ".git", "HEAD")).read().strip()
        if head.startswith("ref:"):
            return open(os.path.join(settings.BASE_DIR, ".git", head[5:])).read().strip()[:7]
        return head[:7]
    except Exception:
        return ""
