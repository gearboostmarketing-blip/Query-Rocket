from django.urls import path

from . import views

app_name = "social"
from core import app_homes

urlpatterns = [
    path("", app_homes.social_home, name="home"),
    path("posts/", views.home, name="queue_all"),
    path("calendar/", views.calendar_view, name="calendar_all"),
    path("sites/<int:site_id>/calendar/", views.calendar_view, name="calendar"),
    path("sites/<int:site_id>/new/", views.new_post, name="new"),
    path("posts/<int:item_id>/", views.post, name="post"),
    path("posts/<int:item_id>/move/", views.move, name="move"),
    path("sites/<int:site_id>/accounts/", views.accounts, name="accounts"),
    path("sites/<int:site_id>/queue/", views.queue_page, name="queue"),
    path("sites/<int:site_id>/connect/<str:which>/", views.connect, name="connect"),
    path("callback/meta/", views.meta_callback, name="meta_callback"),
    path("callback/linkedin/", views.linkedin_callback, name="linkedin_callback"),
    path("items/<int:item_id>/queue/", views.queue, name="queue_item"),
]
