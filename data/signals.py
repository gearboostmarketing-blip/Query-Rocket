"""Signals other areas listen to (CRM turns forms, orders and calls into leads)."""
from django.dispatch import Signal

# sent with person=, event=, message= when a known person sends a form or places an order
person_activity = Signal()
