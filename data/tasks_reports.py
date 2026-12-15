from celery import shared_task


@shared_task
def make_report_drafts():
    """Make last month's report drafts on each client's draft day. Drafts wait for a person to review and send."""
    from . import report
    return [r.id for r in report.due_drafts()]
