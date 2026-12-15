"""Data Rocket → Client reports: choose what goes in, review the draft, add a note, send. Nothing is sent on its own."""
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import report as rpt
from .models import Report
from .views import _client_site


def _month(raw):
    try:
        return date.fromisoformat(raw + "-01" if len(raw) == 7 else raw).replace(day=1)
    except (TypeError, ValueError):
        return rpt.last_month()


@login_required
def reports(request, site_id):
    site, client = _client_site(site_id)
    s = rpt.settings_for(client)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "settings":
            keys = dict(rpt.SECTIONS)
            s.sections = [k for k in request.POST.getlist("sections") if k in keys]
            have = {k for k, _ in rpt.available_numbers(client)} | set(rpt.DEFAULT_NUMBERS)
            s.numbers = [k for k in request.POST.getlist("numbers") if k in have][:12]
            s.recipients = ", ".join(e.strip() for e in request.POST.get("recipients", "").replace(";", ",").split(",") if "@" in e)[:500]
            try:
                s.draft_day = max(0, min(28, int(request.POST.get("draft_day", 3))))
            except ValueError:
                pass
            s.save()
            messages.success(request, "Report settings saved.")
        elif do == "make":
            rep = rpt.make(client, _month(request.POST.get("month")), rebuild=True)
            return redirect("data:report", site_id=site.id, report_id=rep.id)
        return redirect("data:reports", site_id=site.id)
    chosen = set(s.numbers)
    numbers = [(k, label, k in chosen) for k, label in rpt.available_numbers(client)]
    for k in s.numbers:
        if k not in {n[0] for n in numbers}:
            src, m = k.split(":", 1)
            from .metrics import LABELS
            numbers.append((k, LABELS.get((src, m), m), True))
    today = timezone.localdate()
    months = []
    d = rpt.last_month(today)
    for _ in range(12):
        months.append(d)
        d = rpt.last_month(d)
    return render(request, "data/reports.html", {
        "site": site, "client": client, "s": s, "sections": [(k, label, k in s.sections) for k, label in rpt.SECTIONS],
        "numbers": numbers, "rows": Report.objects.filter(client=client)[:24], "months": months,
        "last": rpt.last_month(today)})


@login_required
def report(request, site_id, report_id):
    site, client = _client_site(site_id)
    rep = get_object_or_404(Report, id=report_id, client=client)
    if request.method == "POST":
        do = request.POST.get("do")
        if rep.status == Report.SENT and do != "unlock":
            messages.error(request, "This report has been sent, so it can't change.")
        elif do == "note":
            rep.note = request.POST.get("note", "")[:4000]
            rep.save(update_fields=["note"])
            messages.success(request, "Note saved.")
        elif do == "refresh":
            rpt.make(client, rep.month, rebuild=True)
            messages.success(request, "Numbers refreshed.")
        elif do == "send":
            rep.note = request.POST.get("note", rep.note)[:4000]
            rep.save(update_fields=["note"])
            try:
                to = rpt.send(rep, request.user, request.build_absolute_uri("/"))
                messages.success(request, f"Sent to {', '.join(to)}.")
            except ValueError as exc:
                messages.error(request, str(exc))
            except Exception:
                messages.error(request, "Email isn't working right now. Nothing was sent; try again in a few minutes.")
        return redirect("data:report", site_id=site.id, report_id=rep.id)
    return render(request, "data/report.html", {"site": site, "client": client, "r": rep, "d": rep.data,
                                                "recipients": rpt.recipients(client), "staff_view": True,
                                                "link": request.build_absolute_uri(f"/r/{rep.token}/")})


def public(request, token):
    rep = Report.objects.filter(token=token, status=Report.SENT).select_related("client").first()
    if not rep:
        raise Http404
    Report.objects.filter(id=rep.id).update(views=F("views") + 1)
    resp = render(request, "data/report_public.html", {"r": rep, "d": rep.data})
    resp["X-Robots-Tag"] = "noindex, nofollow"
    resp["Referrer-Policy"] = "no-referrer"
    return resp
