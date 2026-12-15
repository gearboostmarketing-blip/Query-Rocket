from django.urls import path

from . import views

app_name = "aieo"
urlpatterns = [path("sites/<int:site_id>/", views.page, name="page")]
