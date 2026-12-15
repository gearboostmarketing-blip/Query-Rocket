from django.urls import path

from . import views

app_name = "success"
urlpatterns = [
    path("", views.home, name="home"),
    path("calendar/", views.calendar, name="calendar"),
    path("sites/<int:site_id>/", views.client, name="client"),
    path("sites/<int:site_id>/calendar/", views.calendar, name="client_calendar"),
    path("sites/<int:site_id>/talk/", views.talk, name="talk"),
    path("sites/<int:site_id>/snapshots/", views.snapshots, name="snapshots"),
]
