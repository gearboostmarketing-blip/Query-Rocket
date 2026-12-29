"""Online booking: the client's services, open hours and the times a customer can pick.

Booking is a customer's own request, so its confirmation and reminder go out automatically (that's what they asked
for). Everything else a booking sets off (follow-ups) goes through Automations, which are off until turned on."""
import secrets
from datetime import datetime, timedelta

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from . import hours as hours_
from . import leads, notify, public
from .models import Activity, Appointment, BookingSettings, Lead, Service, TimeOff


class CantBook(Exception):
    pass


def settings_for(client):
    s, made = BookingSettings.objects.get_or_create(client=client, defaults={"hours": hours_.WEEKDAYS_8_5})
    return s


def tz_of(client):
    s = BookingSettings.objects.filter(client=client).only("tz").first()
    return s.tz if s else "America/New_York"


def local_label(appt):
    tz = hours_.zone(tz_of(appt.client))
    t = appt.starts_at.astimezone(tz)
    return t.strftime("%A, %B ") + str(t.day) + t.strftime(" at %-I:%M %p").replace(":00 ", " ")


def _busy(client, start, end):
    """Bookings and time off that overlap [start, end), with each booking padded by the buffer."""
    s = settings_for(client)
    pad = timedelta(minutes=s.buffer_minutes)
    appts = list(Appointment.objects.filter(client=client, status=Appointment.BOOKED, starts_at__lt=end + pad,
                                            ends_at__gt=start - pad).values_list("starts_at", "ends_at"))
    off = list(TimeOff.objects.filter(client=client, starts_at__lt=end, ends_at__gt=start).values_list("starts_at", "ends_at"))
    return [(a - pad, b + pad) for a, b in appts], off


def slots(client, service, start_day=None, days=None, now=None):
    """{date: [aware datetimes]} of open start times, in the client's time zone, for the days asked."""
    s = settings_for(client)
    tz = hours_.zone(s.tz)
    now = now or timezone.now()
    earliest = now + timedelta(hours=s.min_notice_hours)
    latest = now + timedelta(days=s.days_ahead)
    start_day = start_day or now.astimezone(tz).date()
    days = min(days or 7, 62)
    length = timedelta(minutes=service.minutes)
    step = timedelta(minutes=max(5, s.step_minutes))
    window_start = datetime.combine(start_day, datetime.min.time(), tzinfo=tz)
    appts, off = _busy(client, window_start, window_start + timedelta(days=days + 1))
    out = {}
    for i in range(days):
        day = start_day + timedelta(days=i)
        times = []
        for open_, close in hours_.ranges_on(s.hours, day, tz):
            t = open_
            while t + length <= close:
                e = t + length
                if earliest <= t <= latest:
                    overlapping = sum(1 for a, b in appts if a < e and b > t)
                    blocked = any(a < e and b > t for a, b in off)
                    if not blocked and overlapping < max(1, s.per_slot):
                        times.append(t)
                t += step
        if times:
            out[day] = times
    return out


def first_open_day(client, service, now=None):
    s = settings_for(client)
    found = slots(client, service, days=min(s.days_ahead + 1, 62), now=now)
    return min(found) if found else None


def book(client, service, start, *, name, email="", phone="", notes="", address="", vid="", by=None):
    """Book a time if it's still open. Locks the client's calendar so two people can't take the last spot."""
    if not service or service.client_id != client.id or not service.active:
        raise CantBook("Pick a service.")
    if not (email or phone):
        raise CantBook("Leave a phone number or email so we can confirm.")
    s = settings_for(client)
    with transaction.atomic():
        BookingSettings.objects.select_for_update().filter(id=s.id).first()
        day = start.astimezone(hours_.zone(s.tz)).date()
        if by is None and start not in slots(client, service, start_day=day, days=1).get(day, []):
            raise CantBook("Sorry, that time was just taken. Please pick another.")
        person = public.person_from(client, email, phone, name, how="booking", vid=vid)
        if person is None:
            raise CantBook("Leave a phone number or email so we can confirm.")
        lead = None
        if "crm" in (client.areas or []):
            summary = f"Booked {service.name} for {start.astimezone(hours_.zone(s.tz)):%b %-d at %-I:%M %p}" + (f". {notes}" if notes else "")
            lead, _ = leads.ensure_lead(person, "booking", summary=summary)
        appt = Appointment.objects.create(client=client, service=service, person=person, lead=lead, starts_at=start,
                                          ends_at=start + timedelta(minutes=service.minutes), notes=notes[:2000],
                                          address=address[:300], booked_by=by)
        leads.log(person, Activity.BOOKED, f"Booked {service.name} for {local_label(appt)}" + (f"\n{notes}" if notes else ""), lead=lead, by=by)
    transaction.on_commit(lambda: confirm.delay(appt.id))
    from . import automation
    transaction.on_commit(lambda: automation.fire("booked", lead=lead, person=person, value=str(service.id), appointment=appt))
    return appt


def manage_url(appt):
    return f"{notify.base_url()}/w/a/{appt.token}/"


def ics(appts, client, name=None):
    """An iCalendar file of these appointments (attachment or the private calendar feed)."""
    from datetime import timezone as dt_tz

    def z(dt):
        return dt.astimezone(dt_tz.utc).strftime("%Y%m%dT%H%M%SZ")

    def esc(t):
        return (t or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Query Rocket//Lead Rocket//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{esc(name or client.name + ' bookings')}"]
    for a in appts:
        who = a.person.name or a.person.phone or a.person.email
        desc = "\n".join(x for x in [f"{who}", a.person.phone, a.person.email, a.address, a.notes] if x)
        lines += ["BEGIN:VEVENT", f"UID:qr-appt-{a.id}@query-rocket", f"DTSTAMP:{z(a.created_at)}", f"DTSTART:{z(a.starts_at)}",
                  f"DTEND:{z(a.ends_at)}", f"SUMMARY:{esc((a.service.name if a.service else 'Appointment') + ' · ' + (who or ''))}",
                  f"DESCRIPTION:{esc(desc)}", f"STATUS:{'CANCELLED' if a.status == Appointment.CANCELLED else 'CONFIRMED'}"]
        if a.address:
            lines.append(f"LOCATION:{esc(a.address)}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def _customer_ics(appt):
    return ics([appt], appt.client, name=appt.client.name)


def _send(appt, subject, body, text_body):
    sent = []
    p = appt.person
    if p.email:
        try:
            notify.email(p, subject, body, attachments=[("appointment.ics", _customer_ics(appt), "text/calendar")])
            sent.append("email")
        except Exception as exc:  # noqa: BLE001 - a failed confirmation is logged, never fatal to the booking
            leads.log(p, Activity.NOTE, f"Couldn't email the confirmation: {exc}", lead=appt.lead)
    s = settings_for(appt.client)
    if p.phone and s.confirm_text:
        try:
            notify.text(p, text_body, add_stop=not Activity.objects.filter(person=p, kind=Activity.TEXT).exists())
            sent.append("text")
        except notify.NotSent:
            pass
        except Exception as exc:  # noqa: BLE001
            leads.log(p, Activity.NOTE, f"Couldn't text the confirmation: {exc}", lead=appt.lead)
    return sent


@shared_task
def confirm(appt_id):
    appt = Appointment.objects.select_related("client", "service", "person", "lead").filter(id=appt_id).first()
    if not appt or appt.status != Appointment.BOOKED:
        return []
    what = appt.service.name if appt.service else "your appointment"
    when = local_label(appt)
    body = (f"Hi {(appt.person.name or '').split(' ')[0] or 'there'},\n\nYou're booked: {what} on {when}."
            + (f"\nAddress: {appt.address}" if appt.address else "")
            + f"\n\nNeed to change it? {manage_url(appt)}\n\n{appt.client.name}")
    text = f"{appt.client.name}: you're booked for {what} on {when}. Change or cancel: {manage_url(appt)}"
    sent = _send(appt, f"Booked: {what}, {when}", body, text)
    from . import alerts
    alerts.booking_alert(appt)
    return sent


@shared_task
def send_reminders(now=None):
    now = now or timezone.now()
    n = 0
    for s in BookingSettings.objects.filter(on=True).exclude(remind_hours=0).select_related("client"):
        due = Appointment.objects.filter(client=s.client, status=Appointment.BOOKED, reminded_at=None, starts_at__gt=now,
                                         starts_at__lte=now + timedelta(hours=s.remind_hours)).select_related("person", "service", "client", "lead")
        for appt in due:
            if not Appointment.objects.filter(id=appt.id, reminded_at=None).update(reminded_at=now):
                continue  # another worker has it
            what = appt.service.name if appt.service else "your appointment"
            when = local_label(appt)
            _send(appt, f"Reminder: {what}, {when}",
                  f"Hi {(appt.person.name or '').split(' ')[0] or 'there'},\n\nA reminder: {what} on {when}.\n\nNeed to change it? {manage_url(appt)}\n\n{appt.client.name}",
                  f"Reminder from {appt.client.name}: {what} on {when}. Change or cancel: {manage_url(appt)}")
            n += 1
    return n


def cancel(appt, by=None, why="", notify_them=True):
    if appt.status != Appointment.BOOKED:
        return False
    appt.status = Appointment.CANCELLED
    appt.save(update_fields=["status"])
    who = "They" if by is None else (by.get_full_name() or by.username)
    leads.log(appt.person, Activity.BOOKED, f"{who} cancelled {appt.service.name if appt.service else 'the appointment'} on {local_label(appt)}"
              + (f": {why}" if why else ""), lead=appt.lead, by=by)
    if by is None:
        from . import alerts
        alerts.booking_alert(appt, cancelled=True)
    elif notify_them:
        _send(appt, f"Cancelled: {local_label(appt)}", f"Your appointment on {local_label(appt)} is cancelled."
              + (f"\n\n{why}" if why else "") + f"\n\nBook another time: {notify.base_url()}/w/{public.widget_of(appt.client).key}/book/\n\n{appt.client.name}",
              f"{appt.client.name}: your appointment on {local_label(appt)} is cancelled. Book again: {notify.base_url()}/w/{public.widget_of(appt.client).key}/book/")
    return True


def reschedule(appt, start, by=None):
    s = settings_for(appt.client)
    with transaction.atomic():
        BookingSettings.objects.select_for_update().filter(id=s.id).first()
        if by is None and (appt.status != Appointment.BOOKED or not appt.service_id):
            raise CantBook("This appointment can't be moved online anymore. Please book a new time or call.")
        day = start.astimezone(hours_.zone(s.tz)).date()
        appt.status = Appointment.CANCELLED  # free its own time while checking
        appt.save(update_fields=["status"])
        if by is None and start not in slots(appt.client, appt.service, start_day=day, days=1).get(day, []):
            appt.status = Appointment.BOOKED
            appt.save(update_fields=["status"])
            raise CantBook("Sorry, that time isn't open. Please pick another.")
        old = local_label(appt)
        appt.starts_at, appt.ends_at = start, start + timedelta(minutes=appt.service.minutes if appt.service else 60)
        appt.status, appt.reminded_at = Appointment.BOOKED, None
        appt.save(update_fields=["starts_at", "ends_at", "status", "reminded_at"])
        leads.log(appt.person, Activity.BOOKED, f"Moved from {old} to {local_label(appt)}", lead=appt.lead, by=by)
    transaction.on_commit(lambda: confirm.delay(appt.id))
    return appt


def parse_start(raw, client):
    try:
        t = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=hours_.zone(tz_of(client)))
    return t


def week_of(client, day=None):
    """The team's view: appointments for the 7 days from `day`."""
    s = settings_for(client)
    tz = hours_.zone(s.tz)
    day = day or timezone.now().astimezone(tz).date()
    start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
    appts = Appointment.objects.filter(client=client, starts_at__gte=start, starts_at__lt=start + timedelta(days=7)).select_related(
        "person", "service").exclude(status=Appointment.CANCELLED)
    by_day = {day + timedelta(days=i): [] for i in range(7)}
    for a in appts:
        by_day.setdefault(a.starts_at.astimezone(tz).date(), []).append(a)
    return by_day


def new_feed_token(s):
    s.feed_token = secrets.token_urlsafe(16)
    s.save(update_fields=["feed_token"])
    return s.feed_token
