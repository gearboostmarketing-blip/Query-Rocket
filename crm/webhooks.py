"""What Twilio calls when a tracking number rings, a call ends, a recording is ready, or a text arrives."""
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from data.ingest import find_or_create_person, phone_hash
from data.models import Person

from . import leads, twilio
from .models import Activity, Call, Lead, PhoneSettings, TrackingNumber


def _xml(body):
    return HttpResponse(body, content_type="text/xml")


def _checked(view):
    """Only Twilio, signed with our Auth Token, gets through."""
    @csrf_exempt
    @require_POST
    def wrapped(request, *args, **kwargs):
        url = request.build_absolute_uri()
        if not twilio.valid_signature(url, request.POST.dict(), request.headers.get("X-Twilio-Signature", "")):
            return HttpResponse("bad signature", status=403)
        return view(request, *args, **kwargs)
    wrapped.__name__ = view.__name__
    return wrapped


@_checked
def voice(request):
    to, caller, sid = request.POST.get("To", ""), twilio.e164(request.POST.get("From", "")), request.POST.get("CallSid", "")
    tn = TrackingNumber.objects.select_related("client").filter(number=to, active=True).first()
    if not tn:
        return _xml(twilio.twiml(twilio.say("Sorry, this number isn't in service."), "<Hangup/>"))
    client = tn.client
    ps, _ = PhoneSettings.objects.get_or_create(client=client)
    call, made = Call.objects.get_or_create(call_sid=sid[:40], defaults={
        "client": client, "tracking": tn, "caller": caller, "started_at": timezone.now(), "status": "ringing"})
    if made and caller:
        known = Person.objects.filter(client=client, phone_hash=phone_hash(caller)).exists()
        person = find_or_create_person(client, phone=caller, how="call",
                                       touch={"first_source": tn.source, "first_medium": tn.source if tn.source in TrackingNumber.WEB else "offline"})
        lead = None
        if person and "crm" in (client.areas or []):
            lead, _ = leads.ensure_lead(person, "call", source=tn.get_source_display(), medium=tn.source)
        call.person, call.lead, call.first_time = person, lead, not known
        call.save(update_fields=["person", "lead", "first_time"])
    if not ps.forward_to:
        return _xml(twilio.twiml(twilio.say("Sorry, we can't take your call right now."), "<Hangup/>"))
    base = request.build_absolute_uri("/").rstrip("/")
    rec = ' record="record-from-answer-dual" recordingStatusCallback="{0}/crm/twilio/recording/"'.format(base) if ps.record else ""
    greet = twilio.say(ps.greeting) if ps.record and ps.greeting else ""
    dial = (f'<Dial timeout="{max(10, min(60, ps.ring_seconds))}" answerOnBridge="true" callerId="{caller or to}" '
            f'action="{base}/crm/twilio/dial/"{rec}><Number>{ps.forward_to}</Number></Dial>')
    return _xml(twilio.twiml(greet, dial))


@_checked
def dial_done(request):
    """The forwarded call finished: answered or missed. Missed callers can leave a voicemail and get a text."""
    call = Call.objects.select_related("client", "tracking", "person", "lead").filter(call_sid=request.POST.get("CallSid", "")).first()
    if not call:
        return _xml(twilio.twiml("<Hangup/>"))
    if "DialCallStatus" not in request.POST:
        # Twilio calls this address again when a voicemail ends. That isn't another missed call.
        return _xml(twilio.twiml("<Hangup/>"))
    status = request.POST.get("DialCallStatus", "")
    answered = status == "completed"
    call.status = "answered" if answered else ("busy" if status == "busy" else "missed" if status == "no-answer" else "failed")
    try:
        call.seconds = int(request.POST.get("DialCallDuration") or 0)
    except ValueError:
        call.seconds = 0
    call.save(update_fields=["status", "seconds"])
    if call.person:
        leads.log(call.person, Activity.CALL_IN if answered else Activity.MISSED,
                  f"{call.seconds // 60}:{call.seconds % 60:02d} on {call.tracking.get_source_display() if call.tracking else 'a tracking number'}"
                  if answered else "Nobody answered", lead=call.lead)
        if answered and call.lead:
            leads.responded(call.lead)
    if answered:
        return _xml(twilio.twiml("<Hangup/>"))
    started = []
    if call.person:
        from . import automation
        started = automation.fire("missed_call", lead=call.lead, person=call.person)
    ps = PhoneSettings.objects.filter(client=call.client).first()
    if not started and ps and ps.text_back and ps.texting_registered and call.caller and call.tracking and not call.texted_back_at:
        try:
            twilio.send_text(call.tracking.number, call.caller, ps.text_back_message)
            call.texted_back_at = timezone.now()
            call.save(update_fields=["texted_back_at"])
            if call.person:
                leads.log(call.person, Activity.TEXT, "Missed-call text sent: " + ps.text_back_message, lead=call.lead)
        except twilio.TwilioError:
            pass  # the call is still recorded; the text simply didn't go
    base = request.build_absolute_uri("/").rstrip("/")
    return _xml(twilio.twiml(twilio.say("Sorry we missed you. Please leave a message after the tone."),
                             f'<Record maxLength="120" playBeep="true" recordingStatusCallback="{base}/crm/twilio/recording/"/>'))


@_checked
def recording(request):
    call = Call.objects.filter(call_sid=request.POST.get("CallSid", "")).first()
    rsid = request.POST.get("RecordingSid", "")
    if call and rsid.startswith("RE"):
        call.recording_sid = rsid[:40]
        try:
            call.recording_seconds = int(request.POST.get("RecordingDuration") or 0)
        except ValueError:
            pass
        call.save(update_fields=["recording_sid", "recording_seconds"])
    return HttpResponse("ok")


@_checked
def sms(request):
    to, sender = request.POST.get("To", ""), twilio.e164(request.POST.get("From", ""))
    tn = TrackingNumber.objects.select_related("client").filter(number=to).first()
    body = (request.POST.get("Body") or "")[:1600]
    if tn and sender:
        from . import automation
        person = find_or_create_person(tn.client, phone=sender, how="text")
        word = body.strip().upper()
        if word in STOP_WORDS:
            # Twilio blocks further texts on its side too; we remember it so nothing even tries.
            if not person.texts_off:
                person.texts_off = True
                person.save(update_fields=["texts_off"])
            automation.stop(person, "Replied STOP")
            leads.log(person, Activity.TEXT, "They texted: " + body + " (opted out of texts)", lead=leads.open_lead(person))
            return _xml(twilio.twiml())
        if word in START_WORDS and person.texts_off:
            person.texts_off = False
            person.save(update_fields=["texts_off"])
        lead = None
        if "crm" in (tn.client.areas or []):
            lead, _ = leads.ensure_lead(person, "text", summary=body, source=tn.get_source_display(), medium=tn.source)
        leads.log(person, Activity.TEXT, "They texted: " + body, lead=lead)
        automation.they_replied(person, "text")
        automation.fire("texted", lead=lead, person=person)
    return _xml(twilio.twiml())  # replies come from people or from Automations, never from here


STOP_WORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "OPTOUT", "OPT OUT", "REVOKE"}
START_WORDS = {"START", "UNSTOP", "YES"}



@csrf_exempt
@require_POST
def woocommerce_order(request):
    """Signed WooCommerce connector callback for optional customer receipts and owner alerts."""
    import hashlib
    import hmac
    import json
    import time

    from django.conf import settings
    from django.http import JsonResponse
    from core.crypto import decrypt
    from core.models import Site

    if len(request.body) > 8192:
        return HttpResponse("too big", status=413)
    sid = request.headers.get("X-QR-Site", "")
    site = Site.objects.select_related("client", "connector").filter(
        id=int(sid) if sid.isdigit() else 0).first()
    conn = getattr(site, "connector", None) if site else None
    secret = decrypt(conn.secret_enc) if conn and conn.secret_enc else ""
    ts = request.headers.get("X-QR-Timestamp", "")
    sig = request.headers.get("X-QR-Signature", "")
    if not secret or not ts.isdigit() or abs(time.time() - int(ts)) > 300:
        return HttpResponse("bad signature", status=401)
    expected = hmac.new(secret.encode(), f"{ts}\n".encode() + hashlib.sha256(request.body).hexdigest().encode(),
                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return HttpResponse("bad signature", status=401)
    try:
        payload = json.loads(request.body)
    except (ValueError, TypeError):
        return HttpResponse("bad json", status=400)
    if not isinstance(payload, dict):
        return HttpResponse("bad json", status=400)

    from .woocommerce_sms import send_order_messages
    sent = send_order_messages(site, payload, settings)
    return JsonResponse({"accepted": True, "messages_attempted": sent}, status=202)
