"""Each test here is a bug that really happened. Keep them passing."""
from crm import public
from crm.models import Activity, Call
from crm.tests import LeadRocketTests as _Lead
from data.models import Event


class LeadStability(_Lead):
    def test_a_voicemail_isnt_another_missed_call(self):
        self.twilio_post("/crm/twilio/voice/", {"To": "+15705550111", "From": "+15705550123", "CallSid": "CA1"})
        self.twilio_post("/crm/twilio/dial/", {"CallSid": "CA1", "DialCallStatus": "no-answer"})
        r = self.twilio_post("/crm/twilio/dial/", {"CallSid": "CA1", "Digits": "hangup", "RecordingUrl": "x"})
        self.assertNotIn("Record", r.content.decode())
        self.assertEqual(Call.objects.get().status, "missed")
        self.assertEqual(Activity.objects.filter(kind=Activity.MISSED).count(), 1)

    def test_an_order_reported_twice_counts_once(self):
        order = [{"k": "order", "v": "visitor0009", "u": "https://joesauto.com/checkout/", "val": "120.50",
                  "id": {"email": "buyer@example.com"}, "p": {"order": "77"}}]
        self.collect(order, server=True)
        self.collect(order, server=True)
        self.assertEqual(Event.objects.filter(kind="order").count(), 1)

    def test_two_links_arent_spam(self):
        self.assertFalse(public.looks_spammy("Photos: https://www.imgur.com/a and https://www.imgur.com/b"))
        self.assertTrue(public.looks_spammy("https://a.co https://b.co https://c.co"))


for _n in [n for n in dir(_Lead) if n.startswith("test_")]:
    setattr(LeadStability, _n, None)  # only the tests above; the rest already run in crm.tests
del _Lead
