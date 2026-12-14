from django.db.models import Count, Q

from .models import Fix, Lesson, Site


def nav(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    from .views_settings import setup_progress
    sites = list(Site.objects.only("id", "name", "url").order_by("name")
                 .annotate(nav_waiting=Count("fixes", filter=Q(fixes__status=Fix.PROPOSED))))
    ops_alert = False
    if request.user.is_superuser:
        from datetime import timedelta

        from django.conf import settings
        from django.utils import timezone

        from .models import HealthSample
        last = HealthSample.objects.only("taken_at", "up").first()
        if not getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
            ops_alert = not last or last.taken_at < timezone.now() - timedelta(minutes=15) or not last.up
    from .checklists import month_start
    from .models import ChecklistEntry
    my_items = ChecklistEntry.objects.filter(checklist__month=month_start(), assignee=request.user, done_at=None).count()
    return {"nav_sites": sites, "ops_alert": ops_alert, "nav_my_items": my_items, "nav_waiting": sum(s.nav_waiting for s in sites),
            "nav_setup": setup_progress() if request.user.is_superuser else None,
            "nav_lessons": Lesson.objects.filter(status=Lesson.SUGGESTED).count() if request.user.is_superuser else 0}
