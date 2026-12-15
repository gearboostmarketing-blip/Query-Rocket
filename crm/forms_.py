"""Forms the client puts on their website. Each answer becomes a lead with where the person came from,
a form entry to look back on, a Data Rocket conversion, and (if they ticked the box) an email subscriber."""
import re

from django.utils import timezone
from django.utils.text import slugify

from data.models import Event
from data.signals import person_activity

from . import public
from .models import Form, FormEntry

TYPES = dict(Form.FIELD_TYPES)
CHOICE_TYPES = ("select", "radio", "checkbox")
MAX_FIELDS = 40

STARTERS = {
    "contact": ("Contact us", [
        {"type": "text", "label": "Name", "role": "name", "required": True, "width": "half"},
        {"type": "phone", "label": "Phone", "required": True, "width": "half"},
        {"type": "email", "label": "Email", "required": False},
        {"type": "textarea", "label": "How can we help?", "role": "message", "required": True},
    ]),
    "quote": ("Get a quote", [
        {"type": "text", "label": "Name", "role": "name", "required": True, "width": "half"},
        {"type": "phone", "label": "Phone", "required": True, "width": "half"},
        {"type": "email", "label": "Email", "required": True},
        {"type": "address", "label": "Job address", "required": False},
        {"type": "select", "label": "What do you need?", "options": ["Repair", "New install", "Inspection", "Something else"], "required": True},
        {"type": "radio", "label": "When?", "options": ["As soon as possible", "Within a month", "Just planning"], "required": False},
        {"type": "textarea", "label": "Tell us about the job", "role": "message", "required": False},
    ]),
    "callback": ("Request a call back", [
        {"type": "text", "label": "Name", "role": "name", "required": True},
        {"type": "phone", "label": "Best number", "required": True},
        {"type": "select", "label": "Best time to call", "options": ["Morning", "Afternoon", "Evening"], "required": False},
    ]),
}


def clean_fields(raw):
    out, ids = [], set()
    for f in (raw or [])[:MAX_FIELDS]:
        if not isinstance(f, dict):
            continue
        t = f.get("type") if f.get("type") in TYPES else "text"
        label = str(f.get("label") or "").strip()[:200] or TYPES[t]
        fid = slugify(str(f.get("id") or label))[:40] or "field"
        base, n = fid, 2
        while fid in ids:
            fid, n = f"{base}-{n}", n + 1
        ids.add(fid)
        item = {"id": fid, "type": t, "label": label, "required": bool(f.get("required")) and t != "heading",
                "width": "half" if f.get("width") == "half" else "full",
                "placeholder": str(f.get("placeholder") or "")[:120], "help": str(f.get("help") or "")[:300]}
        if t in CHOICE_TYPES:
            opts = f.get("options") or []
            if isinstance(opts, str):
                opts = opts.splitlines()
            item["options"] = [str(o).strip()[:120] for o in opts if str(o).strip()][:50] or ["Option 1"]
        role = f.get("role")
        if t == "text" and role == "name":
            item["role"] = "name"
        elif t == "textarea" and role == "message":
            item["role"] = "message"
        out.append(item)
    # Without a field marked as the message, the first long text is it; without a name field, a text labelled "name".
    if not any(x.get("role") == "message" for x in out):
        for x in out:
            if x["type"] == "textarea":
                x["role"] = "message"
                break
    if not any(x.get("role") == "name" for x in out):
        for x in out:
            if x["type"] == "text" and re.search(r"\bname\b", x["label"], re.I):
                x["role"] = "name"
                break
    return out


def new_form(client, starter="contact"):
    name, fields = STARTERS.get(starter, STARTERS["contact"])
    return Form.objects.create(client=client, name=name, fields=clean_fields(fields))


def public_def(form):
    """What the website script needs to draw the form. No internal ids."""
    return {"key": form.key, "name": form.name, "fields": form.fields, "submit": form.submit_label,
            "optin": form.optin_label, "success": form.success_message, "redirect": form.redirect_url}


EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,24}$", re.I)


def validate(form, data):
    """(errors {field id: message}, answers [(field, value)])."""
    errors, answers = {}, []
    values = data.get("fields") if isinstance(data.get("fields"), dict) else {}
    for f in form.fields:
        if f["type"] == "heading":
            continue
        v = values.get(f["id"])
        if f["type"] == "checkbox":
            v = [str(x)[:120] for x in (v if isinstance(v, list) else [v] if v else []) if str(x) in f.get("options", [])]
            text = ", ".join(v)
        else:
            text = str(v or "").strip()[:5000 if f["type"] == "textarea" else 300]
            if f["type"] in ("select", "radio") and text and text not in f.get("options", []):
                text = ""
        if f["required"] and not text:
            errors[f["id"]] = "Please fill this in."
        elif text and f["type"] == "email" and not EMAIL_RE.match(text):
            errors[f["id"]] = "That email doesn't look right."
        elif text and f["type"] == "phone" and len(re.sub(r"\D", "", text)) < 7:
            errors[f["id"]] = "That number looks too short."
        answers.append((f, text))
    if not any(t for f, t in answers if f["type"] in ("email", "phone")):
        for f, _ in answers:
            if f["type"] in ("email", "phone"):
                errors.setdefault(f["id"], "Leave a phone number or email so they can reach you.")
                break
    return errors, answers


def submit(form, data, request):
    """Returns (ok, errors, entry). Spam is kept (marked) but never becomes a lead."""
    errors, answers = validate(form, data)
    if errors:
        return False, errors, None
    email = next((t for f, t in answers if f["type"] == "email" and t), "")
    phone = next((t for f, t in answers if f["type"] == "phone" and t), "")
    name = next((t for f, t in answers if f.get("role") == "name" and t), "")
    message = next((t for f, t in answers if f.get("role") == "message" and t), "")
    others = [f"{f['label']}: {t}" for f, t in answers if t and f["type"] not in ("email", "phone") and f.get("role") not in ("name", "message")]
    summary = "\n".join(([message] if message else []) + others)
    try:
        seconds = float(data.get("ms") or 0) / 1000
    except (TypeError, ValueError):
        seconds = 0
    spam = public.looks_spammy(summary, filled_trap=bool(data.get("website_url")), seconds=seconds)
    page = str(data.get("page") or "")[:500]
    entry = FormEntry.objects.create(form=form, data=[[f["label"], t] for f, t in answers if t], page=page, spam=spam,
                                     at=timezone.now())
    if spam:
        return True, {}, entry
    client = form.client
    person = public.person_from(client, email, phone, name, how="form", vid=data.get("vid"))
    entry.person = person
    site = client.main
    optin = bool(form.optin_label and data.get("optin"))
    if person and site:
        from urllib.parse import urlparse
        event = Event.objects.create(client=client, site=site, person=person, visitor=person.visitors.order_by("-last_seen").first(),
                                     ts=entry.at, kind=Event.FORM, path=(urlparse(page).path or "/")[:500] if page else "",
                                     props={"form": form.name[:60], **({"optin": "1"} if optin else {})})
        person_activity.send(sender=Event, person=person, event=event, message=summary[:1000])
        if optin and form.optin_tag:
            from mailrocket.models import Subscription
            sub = Subscription.objects.filter(client=client, person=person).first()
            if sub and form.optin_tag not in (sub.tags or []):
                sub.tags = (sub.tags or []) + [form.optin_tag]
                sub.save(update_fields=["tags"])
        from . import leads
        entry.lead = leads.open_lead(person)
    entry.save(update_fields=["person", "lead"])
    if entry.lead:
        from . import automation
        automation.fire("form", entry.lead, value=form.key)
    return True, {}, entry
