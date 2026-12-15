from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render

from core import ai
from core.models import Site

from . import actions, agent, score
from .models import Action, AgentRun, AgentTask, ReadinessCheck
from .tasks import run_agent, run_readiness

SUGGESTED_TASKS = {
    "product": [("Find the price of your best-selling product and add it to the cart", "the item is in the cart")],
    "service": [("Request a quote for the main service", "the quote or contact form is filled in and sent"),
                ("Find out if they serve a nearby town and how to book", "the answer is found or a booking is started")],
}


@login_required
def page(request, site_id):
    site = get_object_or_404(Site.objects.select_related("client"), id=site_id)
    main = site.client_main
    if main.id != site.id:
        return redirect("aieo:page", site_id=main.id)
    site = main
    client = site.client
    if request.method == "POST":
        do = request.POST.get("do")
        if do in ("plan", "done", "dismiss", "reopen"):
            a = get_object_or_404(Action, id=request.POST.get("action"), client=client)
            if do == "plan" and a.status == Action.OPEN:
                actions.to_checklist(a, request.user)
                messages.success(request, "On this month's SEO checklist.")
            else:
                a.status = {"done": Action.DONE, "dismiss": Action.DISMISSED, "reopen": Action.OPEN}.get(do, a.status)
                a.save(update_fields=["status"])
        elif do == "refresh":
            cur, _ = score.latest_two(site)
            n = actions.from_scan(site, cur) if cur else 0
            messages.success(request, f"{n} new action{'s' if n != 1 else ''} from the latest scan." if cur else "Run an AI visibility scan first.")
        elif do == "check":
            run_readiness.delay(site.id)
            messages.success(request, "Checking the site now. Refresh in a minute.")
        elif do == "add_task":
            goal = " ".join(request.POST.get("goal", "").split())[:300]
            if goal and site.agent_tasks.filter(active=True).count() < 8:
                AgentTask.objects.create(site=site, goal=goal, success_hint=request.POST.get("hint", "").strip()[:300])
        elif do == "remove_task":
            site.agent_tasks.filter(id=request.POST.get("task")).update(active=False)
        elif do == "run":
            if not ai.ai_enabled():
                messages.error(request, "Add the Anthropic key in Master setup first.")
            else:
                for t in site.agent_tasks.filter(active=True):
                    if not t.runs.filter(status__in=(AgentRun.QUEUED, AgentRun.RUNNING)).exists():
                        run_agent.delay(AgentRun.objects.create(task=t).id)
                messages.success(request, "The agent is trying each job now. It takes a few minutes; nothing is ever sent.")
        return redirect("aieo:page", site_id=site.id)

    cur, prev = score.latest_two(site)
    now, before = score.score(cur), score.score(prev)
    acts = list(Action.objects.filter(client=client).exclude(status=Action.DISMISSED)) if client else []
    check = ReadinessCheck.objects.filter(site=site).first()
    tasks = list(site.agent_tasks.filter(active=True))
    for t in tasks:
        t.last = t.runs.first()
    kinds = {p.page_type for p in site.pages.only("page_type")[:500]}
    suggestions = [s for k, lst in SUGGESTED_TASKS.items() if (k == "product" and "product" in kinds) or (k == "service" and kinds & {"service", "service_location"}) for s in lst]
    return render(request, "aieo/page.html", {
        "site": site, "client": client, "now": now, "before": before, "scan": cur,
        "gaps": score.gaps(cur, [s.domain for s in site.client_sites]) if cur else None,
        "open_actions": [a for a in acts if a.status == Action.OPEN], "planned": [a for a in acts if a.status in (Action.PLANNED, Action.DONE)],
        "check": check, "tasks": tasks, "suggestions": suggestions if not tasks else [], "max_steps": agent.MAX_STEPS,
    })
