from django.urls import path

from . import portal

app_name = "portal"
urlpatterns = [
    path("", portal.home, name="home"),
    path("leads/", portal.lead_list, name="leads"),
    path("leads/<int:lead_id>/", portal.lead, name="lead"),
    path("calls/", portal.calls, name="calls"),
    path("calls/<int:call_id>/recording/", portal.recording, name="recording"),
]
