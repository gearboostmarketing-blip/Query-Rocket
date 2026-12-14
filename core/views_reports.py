"""Monthly client reports and the rankings review list."""
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import rankings, reports
from .models import MonthlyReport, Site


@login_required
def site_rankings(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    return render(request, "core/rankings.html", {"site": site, "r": rankings.flags(site)})


def _month_param(request):
    raw = request.GET.get("m") or request.POST.get("m") or ""
    try:
        y, m = (int(x) for x in raw.split("-"))
        return date(y, m, 1)
    except ValueError:
        return reports.previous_month()


@login_required
def site_report(request, site_id):
    site = get_object_or_404(Site, id=site_id)
    month = _month_param(request)
    if not site.is_client_main:  # one report per client, on its main site
        return redirect(f"/sites/{site.client_main.id}/report/?m={month:%Y-%-m}")
    rep = MonthlyReport.objects.filter(site=site, month=month).first()
    html = reports.render_email(rep)[0] if rep and rep.data else ""
    history = list(MonthlyReport.objects.filter(site=site).exclude(month=month).values_list("month", "status")[:12])
    return render(request, "core/report.html", {
        "site": site, "rep": rep, "month": month, "preview": html, "history": history,
        "recipients": reports.recipients(site), "is_last_month": month == reports.previous_month(),
    })


@login_required
@require_POST
def site_report_action(request, site_id):
    site = get_object_or_404(Site, id=site_id).client_main
    month = _month_param(request)
    do = request.POST.get("do")
    back = redirect(f"/sites/{site.id}/report/?m={month:%Y-%-m}")
    if do == "emails":
        site.report_emails = request.POST.get("emails", "").strip()[:500]
        site.save(update_fields=["report_emails"])
        messages.success(request, "Saved who gets the report.")
        return back
    if do == "build":
        rep = reports.build_report(site, month, rebuild=True)
        messages.success(request, f"{month:%B} report is ready to check.")
        return back
    rep = get_object_or_404(MonthlyReport, site=site, month=month)
    if do == "save":
        rep.summary = request.POST.get("summary", "").strip()
        rep.next_steps = request.POST.get("next_steps", "").strip()
        if rep.status == MonthlyReport.APPROVED:
            rep.status, rep.approved_by, rep.approved_at = MonthlyReport.DRAFT, None, None  # changed after the check
        rep.save()
        messages.success(request, "Saved. Check it once more before it goes out.")
    elif do == "approve":
        if not rep.summary.strip():
            messages.error(request, "Write the summary first.")
            return back
        rep.status, rep.approved_by, rep.approved_at = MonthlyReport.APPROVED, request.user, timezone.now()
        rep.save()
        messages.success(request, "Checked and approved. Send it when you're ready.")
    elif do == "send":
        if rep.status != MonthlyReport.APPROVED:
            messages.error(request, "Approve the report before sending it.")
            return back
        try:
            to = reports.send(rep, request.user)
            messages.success(request, f"Sent to {', '.join(to)}.")
        except Exception as exc:
            rep.error = str(exc)[:1000]
            rep.save(update_fields=["error"])
            messages.error(request, f"Not sent: {exc}")
    return back


@login_required
def reports_home(request):
    month = _month_param(request)
    rows = []
    for site in Site.objects.select_related("client").order_by("name"):
        if not site.is_client_main:
            continue  # covered by the client's report
        rep = MonthlyReport.objects.filter(site=site, month=month).first()
        n = len(site.client_sites)
        rows.append({"site": site, "rep": rep, "has_emails": bool(reports.recipients(site)), "n_sites": n,
                     "name": site.client.name if site.client_id else site.name})
    return render(request, "core/reports_home.html", {"rows": rows, "month": month})
