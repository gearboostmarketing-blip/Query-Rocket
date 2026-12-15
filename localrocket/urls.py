from django.urls import path

from . import views

app_name = "local"
urlpatterns = [
    path("sites/<int:site_id>/reviews/", views.reviews, name="reviews"),
    path("sites/<int:site_id>/profile/", views.profile, name="profile"),
    path("leads/<int:lead_id>/ask-review/", views.ask_review, name="ask_review"),
]
