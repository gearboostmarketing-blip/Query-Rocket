from django.urls import path

from . import views

app_name = "pub"
urlpatterns = [path("m/<str:token>.pdf", views.magnet, name="magnet")]
