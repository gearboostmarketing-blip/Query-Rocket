"""AI drafts from a template and the client's details. A person always edits and approves."""
from core import ai, conf, plans

from .templates_lib import TEMPLATES

TOOL = {"name": "write_content", "description": "The finished draft.",
        "input_schema": {"type": "object", "properties": {
            "title": {"type": "string"}, "body": {"type": "string", "description": "The draft in Markdown (## headings, - bullets)."}},
            "required": ["title", "body"]}}

LENGTH = {"blog": "900 to 1,400 words", "page": "500 to 900 words", "gbp": "under 1,400 characters", "social": "under 600 characters",
          "email": "250 to 450 words", "magnet": "800 to 1,500 words", "video": "a 60 to 90 second script", "other": "as long as it needs"}


def _context(client):
    main = client.main
    prof = (main.profile if main else {}) or {}
    plan = plans.plan_for(client, create=False)
    bits = [f"Business: {client.name}"]
    for k, label in (("business_type", "Type"), ("services", "Services"), ("areas_served", "Areas served"), ("phone", "Phone"),
                     ("address", "Address"), ("hours", "Hours")):
        v = prof.get(k)
        if v:
            bits.append(f"{label}: {', '.join(v) if isinstance(v, list) else v}")
    if main:
        bits.append(f"Website: {main.url}")
    if plan and plan.notes:
        bits.append(f"Team notes on voice and priorities: {plan.notes[:1500]}")
    return "\n".join(bits)


def draft(item):
    t = TEMPLATES.get(item.template)
    outline = t[2] if t else "A clear, useful piece for the business's customers."
    platform = f" for {item.platform.title()}" if item.platform else ""
    system = ("You write marketing content for a small local business in its own plain, warm, specific voice. Answer first, "
              "no filler, no clichés ('look no further', 'in today's fast-paced world'), no made-up facts, prices, awards or "
              "reviews: where a specific is needed and unknown, write [ADD: what's needed] for the team to fill in. US English.")
    prompt = (f"{_context(item.client)}\n\nWrite a {item.get_kind_display().lower()}{platform}, {LENGTH.get(item.kind, '')}.\n"
              f"Framework: {outline}\n" + (f"Working title: {item.title}\n" if item.title else "") +
              (f"Brief: {item.brief}\n" if item.brief else ""))
    out = ai._call_tool(conf.get("AI_MODEL_PROFILE"), system, prompt, TOOL, max_tokens=4000)
    return str(out.get("title", "")).strip()[:300], str(out.get("body", "")).strip()
