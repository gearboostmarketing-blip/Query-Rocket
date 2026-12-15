from django.urls import path

from . import views

app_name = "email"
from core import app_homes

urlpatterns = [
    path("", app_homes.email_home, name="all"),
    path("sites/<int:site_id>/", views.home, name="home"),
    path("sites/<int:site_id>/setup/", views.setup, name="setup"),
    path("sites/<int:site_id>/subscribers/", views.subscribers, name="subscribers"),
    path("sites/<int:site_id>/automations/", views.automations, name="automations"),
    path("sites/<int:site_id>/new/", views.campaign_new, name="new"),
    path("campaigns/<int:campaign_id>/", views.campaign, name="campaign"),
    path("automations/<int:automation_id>/", views.automation, name="automation"),
    path("designs/<int:design_id>/save/", views.design_save, name="design_save"),
    path("designs/<int:design_id>/preview/", views.design_preview, name="design_preview"),
    path("designs/<int:design_id>/templates/", views.design_templates, name="design_templates"),
    path("designs/<int:design_id>/templates/save/", views.template_save, name="template_save"),
    path("designs/<int:design_id>/sections/save/", views.section_save, name="section_save"),
    path("campaigns/<int:campaign_id>/resend/", views.campaign_resend, name="campaign_resend"),
    path("campaigns/<int:campaign_id>/report/", views.campaign_report, name="report"),
    path("subscribers/<int:sub_id>/", views.subscriber, name="subscriber"),
]
