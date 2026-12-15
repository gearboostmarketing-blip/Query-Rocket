"""Keeps each team member inside the areas they were given (Settings → Team). Owners pass everywhere.

Runs after URL resolution, so every page is covered, including ones added later: SEO pages by default,
new area apps by their URL namespace (see areas.page_area)."""
from django.shortcuts import render

from . import areas


class AreaAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated or user.is_superuser:
            return None
        area = areas.page_area(getattr(request, "resolver_match", None))
        if area is None:
            return None
        if area in areas.user_keys(user):
            return None
        return render(request, "core/no_access.html", {"area": areas.BY_KEY.get(area)}, status=403)
