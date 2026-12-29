from django.urls import path

from . import portal

app_name = "portal"
urlpatterns = [
    path("", portal.home, name="home"),
    path("leads/", portal.lead_list, name="leads"),
    path("leads/<int:lead_id>/", portal.lead, name="lead"),
    path("contacts.csv", portal.contacts_csv, name="contacts_csv"),
    path("calls/", portal.calls, name="calls"),
    path("calls/<int:call_id>/recording/", portal.recording, name="recording"),
    path("inbox/", portal.inbox, name="inbox"),
    path("inbox/<int:thread_id>/", portal.chat_thread, name="chat"),
    path("bookings/", portal.bookings, name="bookings"),
]
