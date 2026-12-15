from django.urls import path
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.clickjacking import xframe_options_exempt

from . import widget_views as v

app_name = "widget"


@xframe_options_exempt
@csrf_exempt
def _book(request, key):
    if request.method in ("POST", "OPTIONS"):
        return v.book_submit(request, key)
    return v.book_page(request, key)


urlpatterns = [
    path("optout/<str:token>/", v.optout, name="optout"),
    path("a/<str:token>/", v.manage, name="manage"),
    path("feed/<str:token>.ics", v.feed, name="feed"),
    path("<str:key>/loader.js", v.loader, name="loader"),
    path("<str:key>/f/<str:form_key>/", v.form_page, name="form"),
    path("<str:key>/f/<str:form_key>/submit/", v.form_submit, name="form_submit"),
    path("<str:key>/chat/", v.chat_page, name="chat"),
    path("<str:key>/chat/<str:action>/", v.chat_api, name="chat_api"),
    path("<str:key>/book/", _book, name="book"),
    path("<str:key>/book/slots/", v.book_slots, name="book_slots"),
]
