from django.urls import path

from . import views

app_name = "social"
urlpatterns = [
    path("sites/<int:site_id>/accounts/", views.accounts, name="accounts"),
    path("sites/<int:site_id>/queue/", views.queue_page, name="queue"),
    path("sites/<int:site_id>/connect/<str:which>/", views.connect, name="connect"),
    path("callback/meta/", views.meta_callback, name="meta_callback"),
    path("callback/linkedin/", views.linkedin_callback, name="linkedin_callback"),
    path("items/<int:item_id>/queue/", views.queue, name="queue_item"),
]
