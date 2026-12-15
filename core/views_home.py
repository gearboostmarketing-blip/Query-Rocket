"""Rocket HQ: the owner's scorecard. Everyone else lands in their own app."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from . import areas, scorecard, workspaces
from .models import AppSettings


@login_required
def home(request):
    if not request.user.is_superuser:
        return redirect(workspaces.first_home(request.user, areas.live_keys()))
    app = AppSettings.load()
    if request.method == "POST":
        targets = dict(app.scorecard or {})
        for k in scorecard.KPIS:
            raw = request.POST.get(f"t_{k.key}")
            if raw is None:
                continue
            raw = raw.strip().replace(",", "").replace("$", "").replace("%", "")
            if raw == "":
                targets.pop(k.key, None)
                continue
            try:
                v = float(raw)
                targets[k.key] = v * 100 if k.fmt == "money" else v
            except ValueError:
                pass
        app.scorecard = targets
        app.save(update_fields=["scorecard"])
        messages.success(request, "Targets saved.")
        return redirect(f"/?period={request.POST.get('period', 'week')}")
    period = "month" if request.GET.get("period") == "month" else "week"
    card = scorecard.build(period, targets=app.scorecard or {})
    for _, kpis in card["groups"]:
        for k in kpis:
            k.target_input = "" if k.target is None else (round(k.target / 100) if k.fmt == "money" else round(k.target, 1) if k.target % 1 else int(k.target))
    return render(request, "core/home.html", {"card": card, "period": period, "today": scorecard.needs_you(request.user),
                                              "editing": request.GET.get("edit") == "1"})
