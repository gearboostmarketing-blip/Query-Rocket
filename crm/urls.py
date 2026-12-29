from django.urls import path

from . import contacts, inbound, views, views_growth as g, webhooks

app_name = "crm"
from core import app_homes

urlpatterns = [
    path("", app_homes.crm_home, name="home"),
    path("board/", views.board, name="board_all"),
    path("contacts/", contacts.book, name="contacts_all"),
    path("contacts/take/", contacts.take, name="contacts_take_all"),
    path("sites/<int:site_id>/contacts/", contacts.book, name="contacts"),
    path("sites/<int:site_id>/contacts/take/", contacts.take, name="contacts_take"),
    path("today/", views.today, name="today_all"),
    path("sites/<int:site_id>/today/", views.today, name="today"),
    path("sites/<int:site_id>/pipeline/", views.pipeline, name="pipeline"),
    path("sites/<int:site_id>/calls/", views.calls, name="calls"),
    path("sites/<int:site_id>/setup/", views.setup, name="setup"),
    path("leads/<int:lead_id>/", views.lead, name="lead"),
    path("leads/<int:lead_id>/move/", views.move, name="move"),
    path("calls/<int:call_id>/recording/", views.recording, name="recording"),
    path("sites/<int:site_id>/website/", g.website, name="website"),
    path("sites/<int:site_id>/forms/", g.forms_list, name="forms"),
    path("forms/<int:form_id>/", g.form_edit, name="form"),
    path("forms/<int:form_id>/entries/", g.form_entries, name="form_entries"),
    path("inbox/", g.inbox, name="inbox_all"),
    path("inbox/count/", g.inbox_counts, name="inbox_count"),
    path("sites/<int:site_id>/inbox/", g.inbox, name="inbox"),
    path("chats/<int:thread_id>/", g.chat_thread, name="chat"),
    path("bookings/", g.bookings, name="bookings_all"),
    path("sites/<int:site_id>/bookings/", g.bookings, name="bookings"),
    path("appointments/<int:appt_id>/", g.appointment, name="appointment"),
    path("sites/<int:site_id>/automations/", g.automations, name="automations"),
    path("automations/<int:workflow_id>/", g.automation_edit, name="automation"),
    path("ses/inbound/", inbound.ses_inbound, name="ses_inbound"),
    path("twilio/voice/", webhooks.voice, name="tw_voice"),
    path("twilio/dial/", webhooks.dial_done, name="tw_dial"),
    path("twilio/recording/", webhooks.recording, name="tw_recording"),
    path("twilio/sms/", webhooks.sms, name="tw_sms"),
    path("twilio/woocommerce-order/", webhooks.woocommerce_order, name="tw_woocommerce_order"),
]
