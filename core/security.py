"""Operator console: who is signing in, who is being turned away, and how safely the server is set up."""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.cache import cache
from django.dispatch import receiver
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.utils import timezone

from .auth import LIMIT, _ip

BLOCKED_CACHE = "qr-blocked-ips"


def record(kind, request=None, username="", actor="", detail="", ip=None):
    from .models import SecurityEvent
    try:
        SecurityEvent.objects.create(kind=kind, ip=ip or (_ip(request) if request else None) or None,
                                     username=(username or "")[:150], actor=(actor or "")[:150], detail=(detail or "")[:300])
    except Exception:  # never let the record keeping break a sign-in
        pass


def action(request, detail, username=""):
    from .models import SecurityEvent
    record(SecurityEvent.ACTION, request, username=username, actor=request.user.get_username(), detail=detail)


@receiver(user_logged_in)
def _ok(sender, request, user, **kw):
    from .models import SecurityEvent
    record(SecurityEvent.LOGIN_OK, request, username=user.get_username())


@receiver(user_login_failed)
def _failed(sender, credentials, request=None, **kw):
    from .models import SecurityEvent
    record(SecurityEvent.LOGIN_FAILED, request, username=(credentials or {}).get("username", ""))


def blocked_ips():
    ips = cache.get(BLOCKED_CACHE)
    if ips is None:
        from .models import BlockedIP
        from django.db.models import Q
        try:
            ips = set(BlockedIP.objects.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
                      .values_list("ip", flat=True))
        except Exception:  # before migrate
            ips = set()
        cache.set(BLOCKED_CACHE, ips, 60)
    return ips


def clear_blocked_cache():
    cache.delete(BLOCKED_CACHE)


LOCKDOWN_CACHE = "qr-lockdown"


def lockdown_on():
    on = cache.get(LOCKDOWN_CACHE)
    if on is None:
        from .models import AppSettings
        try:
            on = bool(AppSettings.objects.filter(pk=1, lockdown=True).exists())
        except Exception:  # before migrate
            on = False
        cache.set(LOCKDOWN_CACHE, on, 30)
    return on


class GuardMiddleware:
    """Turns away blocked addresses, and during lockdown signs out everyone but owners."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path in ("/healthz", "/healthz/"):
            return self.get_response(request)
        ip = _ip(request)
        if ip and ip in blocked_ips():
            from .models import SecurityEvent
            if cache.add(f"qr-blocked-logged:{ip}", 1, 3600):  # one record an hour per address
                record(SecurityEvent.BLOCKED, ip=ip, detail=request.path[:300])
            return HttpResponseForbidden("This address is blocked.", content_type="text/plain")
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not user.is_superuser and lockdown_on():
            logout(request)
            from django.contrib import messages
            messages.error(request, "Query Rocket is in lockdown. Only owners can sign in right now.")
            return redirect("login")
        return self.get_response(request)


# ---------------------------------------------------------------- the checks

def _c(level, title, detail=""):
    return {"level": level, "title": title, "detail": detail}


def checks():
    from django.contrib.auth.models import User

    from . import conf
    from .models import SiteConnector
    out = []
    if settings.DEBUG:
        out.append(_c("bad", "Debug mode is on", "Error pages show code and settings to anyone. Set DJANGO_DEBUG=False in .env."))
    else:
        out.append(_c("ok", "Debug mode is off"))
    key = settings.SECRET_KEY or ""
    if len(key) < 40 or len(set(key)) < 10 or "insecure" in key or "change" in key.lower():
        out.append(_c("bad", "Weak secret key", "DJANGO_SECRET_KEY should be 50+ random characters. Changing it signs everyone out "
                      "and makes saved keys and plugin secrets unreadable, so re-enter them afterward."))
    else:
        out.append(_c("ok", "Strong secret key"))
    if "*" in settings.ALLOWED_HOSTS:
        out.append(_c("warn", "Any web address is accepted", "DJANGO_ALLOWED_HOSTS has *. List only your hub's address."))
    if not settings.DEBUG:
        https = getattr(settings, "SESSION_COOKIE_SECURE", False) and getattr(settings, "SECURE_HSTS_SECONDS", 0)
        out.append(_c("ok" if https else "warn", "HTTPS-only sign-in cookies" if https else "Sign-in cookies can travel without HTTPS"))
    if lockdown_on():
        out.append(_c("warn", "Lockdown is on", "Only owners can sign in, and autopilot is stopped."))

    owners = User.objects.filter(is_superuser=True, is_active=True)
    out.append(_c("ok" if owners.count() <= 3 else "warn", f"{owners.count()} owner account{'s' if owners.count() != 1 else ''}",
                  "Owners can see this console and change everything." + (" Keep this list short." if owners.count() > 3 else "")))
    stale = User.objects.filter(is_active=True).exclude(last_login__gte=timezone.now() - timedelta(days=90))
    if stale.exists():
        names = ", ".join(u.get_username() for u in stale[:5])
        out.append(_c("warn", f"{stale.count()} account{'s' if stale.count() != 1 else ''} unused for 90+ days",
                      f"{names}. Lock accounts nobody uses."))
    from .models import SecurityEvent
    fails = SecurityEvent.objects.filter(kind=SecurityEvent.LOGIN_FAILED, at__gte=timezone.now() - timedelta(days=1)).count()
    if fails >= 50:
        out.append(_c("warn", f"{fails} failed sign-ins today", "Someone may be guessing passwords. Block the addresses below."))
    if not conf.get("REPORT_EMAIL_TO"):
        out.append(_c("info", "No report email set", "Weekly reports and alerts have nowhere to go. Add one in Settings."))
    if getattr(settings, "GOOGLE_REDIRECT_URI", "").startswith("http://") and not settings.DEBUG:
        out.append(_c("warn", "Google sign-in returns over plain HTTP", "Set GOOGLE_REDIRECT_URI to an https:// address."))
    unsigned = SiteConnector.objects.filter(secret_enc="").count()
    if unsigned:
        out.append(_c("info", f"{unsigned} site{'s' if unsigned != 1 else ''} without the WordPress plugin connected"))
    out.append(_c("info", "Back up the droplet", "Query Rocket doesn't make its own backups. Turn on DigitalOcean's weekly droplet "
                  "backups so the database can be restored."))
    order = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
    out.sort(key=lambda c: order[c["level"]])
    return out


def locked_out_now():
    """Addresses currently locked out by the 8-failures rule, from the last 15 minutes of failures."""
    from django.db.models import Count

    from .models import SecurityEvent
    since = timezone.now() - timedelta(minutes=15)
    return list(SecurityEvent.objects.filter(kind=SecurityEvent.LOGIN_FAILED, at__gte=since).exclude(ip=None)
                .values("ip").annotate(n=Count("id")).filter(n__gte=LIMIT).order_by("-n"))


def top_failures(field="ip", days=1, limit=8):
    from django.db.models import Count, Max

    from .models import SecurityEvent
    qs = SecurityEvent.objects.filter(kind=SecurityEvent.LOGIN_FAILED, at__gte=timezone.now() - timedelta(days=days))
    if field == "ip":
        qs = qs.exclude(ip=None)
    else:
        qs = qs.exclude(username="")
    return list(qs.values(field).annotate(n=Count("id"), last=Max("at")).order_by("-n")[:limit])
