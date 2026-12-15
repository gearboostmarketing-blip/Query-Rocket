"""Forms and orders that Data Rocket collects become leads here, without anyone typing them in."""
from django.dispatch import receiver

from data.models import Event
from data.signals import person_activity

from . import leads
from .models import Activity, Lead


@receiver(person_activity)
def on_person_activity(sender, person, event, message="", **kwargs):
    client = person.client
    if "crm" not in (client.areas or []):
        return  # the client's plan doesn't include the CRM: Data still records it
    if event.kind == Event.ORDER:
        lead, made = leads.ensure_lead(person, "order", at=event.ts, value_cents=event.value_cents,
                                       summary=f"Order {event.props.get('order', '')}".strip(), stage=Lead.WON)
        if not made and lead.is_open:
            leads.set_stage(lead, Lead.WON, value_cents=(lead.value_cents or 0) + event.value_cents)
        leads.log(person, Activity.ORDER, f"Ordered online, {event.value_cents / 100:.2f}", lead=lead, at=event.ts)
    elif event.kind == Event.FORM:
        lead, _ = leads.ensure_lead(person, "form", at=event.ts, summary=message)
        leads.log(person, Activity.FORM, message or f"Sent a form on {event.path}", lead=lead, at=event.ts)
