from django.urls import path

from . import views

app_name = "unsub"
urlpatterns = [
    path("u/<str:token>/", views.unsubscribe, name="page"),
    path("ses/events/", views.ses_events, name="ses_events"),
]
