"""Operator console (/ops/): server health and security. Owners (superusers) only; everyone else gets a 404."""
import ipaddress
from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.db import connection
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import conf, ops, security
from .auth import _ip
from .models import AppSettings, BlockedIP, SecurityEvent


def owner_only(view):
    @wraps(view)
    @login_required
    def wrapped(request, *a, **kw):
        if not (request.user.is_active and request.user.is_superuser):
            raise Http404
        return view(request, *a, **kw)
    return wrapped


def healthz(request):
    """Public, tiny: used by the 5-minute check and by any outside uptime monitor."""
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
    except Exception:
        return HttpResponse("database down", status=503, content_type="text/plain")
    return HttpResponse("ok", content_type="text/plain")


@owner_only
def health(request):
    return render(request, "core/ops_health.html", {"r": ops.report(), "tab": "health"})


@owner_only
@require_POST
def health_check_now(request):
    ops.collect()
    messages.success(request, "Took a fresh reading.")
    return redirect("ops_health")


@owner_only
def security_page(request):
    now = timezone.now()
    day = now - timedelta(days=1)
    events = SecurityEvent.objects.all()
    kind = request.GET.get("kind", "")
    if kind in dict(SecurityEvent.KINDS):
        events = events.filter(kind=kind)
    return render(request, "core/ops_security.html", {
        "tab": "security",
        "checks": security.checks(),
        "stats": {
            "ok": SecurityEvent.objects.filter(kind=SecurityEvent.LOGIN_OK, at__gte=day).count(),
            "failed": SecurityEvent.objects.filter(kind=SecurityEvent.LOGIN_FAILED, at__gte=day).count(),
            "locked": len(security.locked_out_now()),
            "blocked": BlockedIP.objects.count(),
        },
        "locked_now": security.locked_out_now(),
        "by_ip": security.top_failures("ip"),
        "by_name": security.top_failures("username"),
        "blocked": BlockedIP.objects.all()[:100],
        "people": User.objects.order_by("-is_superuser", "-is_staff", "username"),
        "sessions": _sessions_by_user(),
        "events": events[:100], "kind": kind, "kinds": SecurityEvent.KINDS,
        "lockdown": security.lockdown_on(), "paused": bool(conf.get("AUTOPILOT_PAUSED")),
        "my_ip": _ip(request),
    })


def _sessions_by_user():
    counts = {}
    for s in Session.objects.filter(expire_date__gt=timezone.now()):
        uid = s.get_decoded().get("_auth_user_id")
        if uid:
            counts[int(uid)] = counts.get(int(uid), 0) + 1
    return counts


def _sign_out(user_id=None, keep_key=None):
    n = 0
    for s in Session.objects.filter(expire_date__gt=timezone.now()):
        uid = s.get_decoded().get("_auth_user_id")
        if uid and (user_id is None or int(uid) == user_id) and s.session_key != keep_key:
            s.delete()
            n += 1
    return n


def _app():
    app, _ = AppSettings.objects.get_or_create(pk=1)
    return app


@owner_only
@require_POST
def security_action(request):
    do = request.POST.get("do", "")
    me = request.user

    if do == "block":
        raw = request.POST.get("ip", "").strip()
        try:
            ip = str(ipaddress.ip_address(raw))
        except ValueError:
            messages.error(request, f"“{raw}” isn't an IP address.")
            return redirect("ops_security")
        if ip == _ip(request):
            messages.error(request, "That's the address you're using right now, so it wasn't blocked.")
            return redirect("ops_security")
        hours = request.POST.get("hours", "")
        expires = timezone.now() + timedelta(hours=int(hours)) if hours.isdigit() and int(hours) > 0 else None
        BlockedIP.objects.update_or_create(ip=ip, defaults={"reason": request.POST.get("reason", "")[:200],
                                                            "added_by": me.get_username(), "expires_at": expires})
        security.clear_blocked_cache()
        security.action(request, f"Blocked {ip}" + (f" for {hours} hours" if expires else ""))
        messages.success(request, f"{ip} is blocked.")

    elif do == "unblock":
        b = get_object_or_404(BlockedIP, pk=request.POST.get("id"))
        b.delete()
        security.clear_blocked_cache()
        security.action(request, f"Unblocked {b.ip}")
        messages.success(request, f"{b.ip} can reach Query Rocket again.")

    elif do == "clear_lockout":
        ip = request.POST.get("ip", "")
        cache.delete(f"qr-login-fail:{ip}")
        SecurityEvent.objects.filter(kind=SecurityEvent.LOGIN_FAILED, ip=ip,
                                     at__gte=timezone.now() - timedelta(minutes=15)).delete()
        security.action(request, f"Lifted the sign-in lockout on {ip}")
        messages.success(request, f"{ip} can try signing in again.")

    elif do in ("sign_out", "lock", "unlock"):
        user = get_object_or_404(User, pk=request.POST.get("user"))
        if user == me and do != "sign_out":
            messages.error(request, "You can't lock your own account.")
            return redirect("ops_security")
        if do == "lock" and user.is_superuser and User.objects.filter(is_superuser=True, is_active=True).count() <= 1:
            messages.error(request, "That's the last owner account, so it stays open.")
            return redirect("ops_security")
        if do == "sign_out":
            n = _sign_out(user.id, keep_key=request.session.session_key if user == me else None)
            security.action(request, f"Signed out {n} session{'s' if n != 1 else ''}", username=user.get_username())
            messages.success(request, f"Signed {user.get_username()} out everywhere" + (" else." if user == me else "."))
        else:
            user.is_active = do == "unlock"
            user.save(update_fields=["is_active"])
            if do == "lock":
                _sign_out(user.id)
            security.action(request, "Locked account" if do == "lock" else "Unlocked account", username=user.get_username())
            messages.success(request, f"{user.get_username()} is {'locked' if do == 'lock' else 'unlocked'}.")

    elif do == "sign_out_everyone":
        n = _sign_out(keep_key=request.session.session_key)
        security.action(request, f"Signed out everyone else ({n} session{'s' if n != 1 else ''})")
        messages.success(request, "Everyone else is signed out. They'll need their password to come back.")

    elif do in ("lockdown_on", "lockdown_off"):
        app = _app()
        app.lockdown = do == "lockdown_on"
        fields = ["lockdown"]
        if app.lockdown:
            app.autopilot_paused = True
            fields.append("autopilot_paused")
            for u in User.objects.filter(is_superuser=False):
                _sign_out(u.id)
        app.save(update_fields=fields)
        cache.delete(security.LOCKDOWN_CACHE)
        conf.clear()
        security.action(request, "Turned lockdown on" if app.lockdown else "Turned lockdown off")
        messages.success(request, "Lockdown is on. Only owners can sign in, and autopilot is paused."
                         if app.lockdown else "Lockdown is off. Autopilot stays paused until you resume it.")

    elif do in ("pause", "resume"):
        app = _app()
        app.autopilot_paused = do == "pause"
        app.save(update_fields=["autopilot_paused"])
        conf.clear()
        security.action(request, "Paused autopilot everywhere" if do == "pause" else "Resumed autopilot")
        messages.success(request, "Autopilot is paused on every site." if do == "pause" else "Autopilot resumed.")
    else:
        raise Http404
    return redirect("ops_security")
