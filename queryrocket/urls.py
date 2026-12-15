from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from core.auth import ThrottledLoginView

admin.site.login = ThrottledLoginView.as_view(template_name="core/login.html", extra_context={"next": "/admin/"})

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", ThrottledLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("billing/", include("billing.urls")),
    path("data/", include("data.urls")),
    path("crm/", include("crm.urls")),
    path("my/", include("crm.portal_urls")),
    path("aieo/", include("aieo.urls")),
    path("local/", include("localrocket.urls")),
    path("content/", include("content.urls")),
    path("p/", include("content.public_urls")),
    path("email/", include("mailrocket.urls")),
    path("social/", include("social.urls")),
    path("success/", include("success.urls")),
    path("images/", include("core.urls_images")),
    path("s/", include("success.public_urls")),
    path("e/", include("mailrocket.public_urls")),
    path("r/", include("data.public_urls")),
    path("w/", include("crm.widget_urls")),
    path("", include("core.urls")),
]
