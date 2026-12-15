from django.urls import path

from . import views_reports

app_name = "report"
urlpatterns = [path("<str:token>/", views_reports.public, name="public")]
