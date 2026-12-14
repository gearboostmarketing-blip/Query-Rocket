from django.db.models import Count, Q

from .models import Fix, Lesson, Site


def nav(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    from .views_settings import setup_progress
    sites = list(Site.objects.only("id", "name", "url").order_by("name")
                 .annotate(nav_waiting=Count("fixes", filter=Q(fixes__status=Fix.PROPOSED))))
    return {"nav_sites": sites, "nav_waiting": sum(s.nav_waiting for s in sites),
            "nav_setup": setup_progress(),
            "nav_lessons": Lesson.objects.filter(status=Lesson.SUGGESTED).count() if request.user.is_superuser else 0}
