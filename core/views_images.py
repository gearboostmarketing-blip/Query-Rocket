"""JSON endpoints for the image picker: the client's WordPress media library, via the plugin."""
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from . import connector, wp_images
from .models import Site


def _site(site_id):
    site = get_object_or_404(Site.objects.select_related("client", "connector"), id=site_id)
    return site.client_main if site.client_id else site


def _fail(exc, status=502):
    return JsonResponse({"error": str(exc)}, status=status)


def _not_ready(site):
    return JsonResponse({"error": f"{site.domain} needs the Query Rocket Connector plugin {wp_images.MIN_PLUGIN} or newer "
                                  "to browse its WordPress media library. Update the plugin, then try again."}, status=409)


@login_required
def library(request, site_id):
    site = _site(site_id)
    if not wp_images.ready(site):
        return _not_ready(site)
    try:
        page = max(1, int(request.GET.get("page") or 1))
    except ValueError:
        page = 1
    try:
        return JsonResponse(wp_images.library(site, request.GET.get("q", ""), page))
    except connector.ConnectorError as exc:
        return _fail(exc)


@login_required
@require_POST
def upload(request, site_id):
    site = _site(site_id)
    if not wp_images.ready(site):
        return _not_ready(site)
    f = request.FILES.get("file")
    if not f:
        return JsonResponse({"error": "Choose an image."}, status=400)
    try:
        item = wp_images.upload(site, f.read(wp_images.MAX_UPLOAD + 1), f.name, request.POST.get("alt", ""))
    except wp_images.Refused as exc:
        return _fail(exc, 400)
    except connector.ConnectorError as exc:
        return _fail(f"WordPress didn't take it: {exc}")
    return JsonResponse(item)


@login_required
@require_POST
def alt(request, site_id, attachment_id):
    site = _site(site_id)
    if not wp_images.ready(site):
        return _not_ready(site)
    try:
        return JsonResponse(wp_images.set_alt(site, attachment_id, request.POST.get("alt", "")))
    except connector.ConnectorError as exc:
        return _fail(exc)
