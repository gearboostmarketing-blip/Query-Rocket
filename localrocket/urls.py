from django.urls import path

from . import views

app_name = "local"
from core import app_homes

urlpatterns = [
    path("", app_homes.local_home, name="home"),
    path("sites/<int:site_id>/reviews/", views.reviews, name="reviews"),
    path("sites/<int:site_id>/profile/", views.profile, name="profile"),
    path("leads/<int:lead_id>/ask-review/", views.ask_review, name="ask_review"),
    path("sites/<int:site_id>/requests/", views.review_requests, name="requests"),
    path("sites/<int:site_id>/listings/", views.listings_page, name="listings"),
]
