"""Public: client WordPress sites ask here for the connector's newest version. Holds no client data."""
from django.http import Http404, HttpResponse, JsonResponse
from django.views.decorators.http import require_safe

from .plugin_release import NOTES, hub_address, release


@require_safe
def update_info(request):
    r = release()
    base = hub_address() or request.build_absolute_uri("/").rstrip("/")
    resp = JsonResponse({"version": r["version"], "requires": r["requires"], "requires_php": r["requires_php"],
                         "sha256": r["sha256"], "notes": NOTES.get(r["version"], []),
                         "package": f"{base}/connector/query-rocket-connector-{r['version']}.zip"})
    resp["Cache-Control"] = "no-cache"
    return resp


@require_safe
def package(request, version):
    r = release()
    if version != r["version"]:
        raise Http404
    resp = HttpResponse(r["data"], content_type="application/zip")
    resp["Content-Disposition"] = f'attachment; filename="query-rocket-connector-{version}.zip"'
    resp["Cache-Control"] = "no-cache"
    return resp
