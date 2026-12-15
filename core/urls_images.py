from django.urls import path

from . import views_images

app_name = "images"
urlpatterns = [
    path("sites/<int:site_id>/library/", views_images.library, name="library"),
    path("sites/<int:site_id>/upload/", views_images.upload, name="upload"),
    path("sites/<int:site_id>/alt/<int:attachment_id>/", views_images.alt, name="alt"),
]
