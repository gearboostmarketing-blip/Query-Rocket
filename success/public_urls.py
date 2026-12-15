from django.urls import path

from . import views

app_name = "snap"
urlpatterns = [path("<str:token>/", views.public, name="public")]
