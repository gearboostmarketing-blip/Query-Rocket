from django.urls import path

from . import views, webhooks

app_name = "crm"
from core import app_homes

urlpatterns = [
    path("", app_homes.crm_home, name="home"),
    path("today/", views.today, name="today_all"),
    path("sites/<int:site_id>/today/", views.today, name="today"),
    path("sites/<int:site_id>/pipeline/", views.pipeline, name="pipeline"),
    path("sites/<int:site_id>/calls/", views.calls, name="calls"),
    path("sites/<int:site_id>/setup/", views.setup, name="setup"),
    path("leads/<int:lead_id>/", views.lead, name="lead"),
    path("leads/<int:lead_id>/move/", views.move, name="move"),
    path("calls/<int:call_id>/recording/", views.recording, name="recording"),
    path("twilio/voice/", webhooks.voice, name="tw_voice"),
    path("twilio/dial/", webhooks.dial_done, name="tw_dial"),
    path("twilio/recording/", webhooks.recording, name="tw_recording"),
    path("twilio/sms/", webhooks.sms, name="tw_sms"),
]
