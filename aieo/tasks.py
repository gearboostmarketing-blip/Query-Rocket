from celery import shared_task


@shared_task
def run_agent(run_id):
    from . import agent
    from .models import AgentRun
    r = AgentRun.objects.select_related("task__site").filter(id=run_id).first()
    if r:
        agent.run(r)


@shared_task
def run_readiness(site_id):
    from core.models import Site
    from . import readiness
    site = Site.objects.filter(id=site_id).first()
    if site:
        readiness.run_check(site)


@shared_task
def actions_after_scan(scan_id):
    """Called when an AI visibility scan finishes."""
    from core.models import AIScan
    from . import actions
    scan = AIScan.objects.select_related("site").filter(id=scan_id).first()
    if scan:
        actions.from_scan(scan.site, scan)
