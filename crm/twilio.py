"""Twilio, over HTTPS: phone numbers that forward to the client, recordings, and texts.

Twilio is the pipe; Query Rocket keeps the calls, people and leads. Every webhook from Twilio is checked against
Twilio's signature, so nobody else can post fake calls.
"""
import base64
import hashlib
import hmac
import re
from xml.sax.saxutils import escape

import httpx

from core import conf

API = "https://api.twilio.com/2010-04-01"
TRANSPORT = None  # tests swap in httpx.MockTransport


class TwilioError(Exception):
    pass


def creds():
    return (conf.get("TWILIO_ACCOUNT_SID") or "").strip(), (conf.get("TWILIO_AUTH_TOKEN") or "").strip()


def configured():
    sid, token = creds()
    return sid.startswith("AC") and bool(token)


def e164(raw, default_country="1"):
    """'(570) 555-0100' -> '+15705550100'. '' when it can't be a phone number."""
    raw = (raw or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        return "+" + digits if 8 <= len(digits) <= 15 else ""
    if len(digits) == 10:
        return f"+{default_country}{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ""


def pretty(number):
    d = re.sub(r"\D", "", number or "")
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" if len(d) == 10 else number


def valid_signature(url, params, signature):
    """Twilio's X-Twilio-Signature: HMAC-SHA1 of the full URL plus the sorted POST fields, base64."""
    _, token = creds()
    if not token or not signature:
        return False
    data = url + "".join(f"{k}{v}" for k, v in sorted(params.items()))
    expected = base64.b64encode(hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(expected, signature)


def _req(method, path, data=None, params=None):
    sid, token = creds()
    if not configured():
        raise TwilioError("Twilio isn't connected yet. Add the Account SID and Auth Token on Calls → Setup.")
    try:
        with httpx.Client(transport=TRANSPORT, timeout=30, auth=(sid, token)) as c:
            r = c.request(method, f"{API}/Accounts/{sid}{path}", data=data, params=params)
    except httpx.HTTPError as exc:
        raise TwilioError(f"Couldn't reach Twilio ({exc.__class__.__name__}). Try again.") from exc
    if r.status_code >= 400:
        try:
            msg = r.json().get("message")
        except ValueError:
            msg = None
        raise TwilioError(msg or f"Twilio said HTTP {r.status_code}")
    return r.json() if r.content else {}


def search_numbers(area_code="", near_number="", limit=10):
    params = {"PageSize": limit, "VoiceEnabled": "true", "SmsEnabled": "true"}
    if area_code:
        params["AreaCode"] = area_code
    if near_number:
        params["NearNumber"] = near_number
    return _req("GET", "/AvailablePhoneNumbers/US/Local.json", params=params).get("available_phone_numbers", [])


def buy_number(number, base_url, label=""):
    """Buys a number (Twilio bills monthly) and points its calls and texts at Query Rocket."""
    return _req("POST", "/IncomingPhoneNumbers.json", data={
        "PhoneNumber": number, "FriendlyName": label[:64] or "Query Rocket",
        "VoiceUrl": f"{base_url}/crm/twilio/voice/", "VoiceMethod": "POST",
        "SmsUrl": f"{base_url}/crm/twilio/sms/", "SmsMethod": "POST",
    })


def point_number(sid, base_url):
    """Point a number you already own in Twilio at Query Rocket."""
    return _req("POST", f"/IncomingPhoneNumbers/{sid}.json", data={
        "VoiceUrl": f"{base_url}/crm/twilio/voice/", "VoiceMethod": "POST",
        "SmsUrl": f"{base_url}/crm/twilio/sms/", "SmsMethod": "POST"})


def release_number(sid):
    return _req("DELETE", f"/IncomingPhoneNumbers/{sid}.json")


def send_text(from_number, to_number, body, max_length=600):
    """Send an SMS; longer transactional messages may use multiple billable segments."""
    return _req("POST", "/Messages.json", data={"From": from_number, "To": to_number, "Body": body[:max_length]})


def recording_audio(recording_sid):
    """The recording's MP3 bytes, fetched with our credentials (recordings are never public links)."""
    sid, token = creds()
    if not re.match(r"^RE[0-9a-f]{32}$", recording_sid or ""):
        raise TwilioError("Unknown recording.")
    with httpx.Client(transport=TRANSPORT, timeout=60, auth=(sid, token)) as c:
        r = c.get(f"{API}/Accounts/{sid}/Recordings/{recording_sid}.mp3")
    if r.status_code >= 400:
        raise TwilioError("Twilio couldn't find that recording.")
    return r.content


def twiml(*parts):
    return '<?xml version="1.0" encoding="UTF-8"?><Response>' + "".join(parts) + "</Response>"


def say(text):
    return f"<Say>{escape(text)}</Say>"
