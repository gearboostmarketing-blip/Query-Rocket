from django.urls import path

from . import views

app_name = "email"
urlpatterns = [
    path("sites/<int:site_id>/", views.home, name="home"),
    path("sites/<int:site_id>/setup/", views.setup, name="setup"),
    path("sites/<int:site_id>/subscribers/", views.subscribers, name="subscribers"),
    path("sites/<int:site_id>/automations/", views.automations, name="automations"),
    path("sites/<int:site_id>/new/", views.campaign_new, name="new"),
    path("campaigns/<int:campaign_id>/", views.campaign, name="campaign"),
    path("automations/<int:automation_id>/", views.automation, name="automation"),
]
