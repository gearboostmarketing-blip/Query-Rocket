from django.urls import path

from . import views

app_name = "content"
from core import app_homes

urlpatterns = [
    path("", app_homes.content_home, name="home"),
    path("calendar/", views.calendar_view, name="calendar_all"),
    path("sites/<int:site_id>/calendar/", views.calendar_view, name="calendar"),
    path("sites/<int:site_id>/meetings/", views.meetings, name="meetings"),
    path("sites/<int:site_id>/new/", views.new_item, name="new"),
    path("items/<int:item_id>/", views.item, name="item"),
    path("items/<int:item_id>/move/", views.move, name="move"),
    path("items/<int:item_id>/autosave/", views.autosave, name="autosave"),
    path("items/<int:item_id>/revisions/", views.revisions, name="revisions"),
    path("items/<int:item_id>/rewrite/", views.rewrite, name="rewrite"),
    path("items/<int:item_id>/brief/", views.brief, name="brief"),
]
