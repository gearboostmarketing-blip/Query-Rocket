from django.urls import path

from . import views_reports, views

app_name = "data"
from core import app_homes

urlpatterns = [
    path("", app_homes.data_home, name="home"),
    path("collect/", views.collect, name="collect"),
    path("sites/<int:site_id>/", views.dashboard, name="dashboard"),
    path("sites/<int:site_id>/website/", views.overview, name="overview"),
    path("sites/<int:site_id>/export.csv", views.export_metrics, name="export"),
    path("sites/<int:site_id>/people/", views.people, name="people"),
    path("sites/<int:site_id>/setup/", views.setup, name="setup"),
    path("sites/<int:site_id>/reports/", views_reports.reports, name="reports"),
    path("sites/<int:site_id>/reports/<int:report_id>/", views_reports.report, name="report"),
    path("people/<int:person_id>/", views.person, name="person"),
]
