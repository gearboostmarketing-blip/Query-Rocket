"""Agent test runs: an AI agent tries a real job on the client's site, the way a customer's AI agent would.

It reads each page through its accessibility snapshot (what agents and screen readers see), then clicks, types and
picks options, step by step. Safety:
  * it never sends anything: any form submission or other non-GET request to the site is stopped and counted as
    "reached the point of sending", which is success for enquiry and booking goals;
  * it never leaves the client's own domains;
  * it stops after MAX_STEPS.
"""
import logging
from urllib.parse import urlparse

from django.utils import timezone

from core import ai, conf

from .models import AgentRun

log = logging.getLogger(__name__)
MAX_STEPS = 14
SNAPSHOT_CHARS = 12000

TOOLS = [
    {"name": "click", "description": "Click a link or button, by its visible name.",
     "input_schema": {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]}},
    {"name": "fill", "description": "Type into a field, by its label or placeholder.",
     "input_schema": {"type": "object", "properties": {"target": {"type": "string"}, "value": {"type": "string"}},
                      "required": ["target", "value"]}},
    {"name": "choose", "description": "Pick an option in a dropdown, by the dropdown's label and the option's text.",
     "input_schema": {"type": "object", "properties": {"target": {"type": "string"}, "option": {"type": "string"}},
                      "required": ["target", "option"]}},
    {"name": "finish", "description": "Stop. success=true only if the goal is done (or the form is filled and the send button pressed).",
     "input_schema": {"type": "object", "properties": {"success": {"type": "boolean"},
                                                       "summary": {"type": "string", "description": "One or two plain sentences: what happened, and where it got stuck if it did."}},
                      "required": ["success", "summary"]}},
]
SYSTEM = ("You are a customer's AI shopping and booking agent using a small business's website. Work toward the goal "
          "using only what the page shows. Use realistic test details: name Test Customer, email test@example.com, "
          "phone 555-010-0199, and plausible answers for anything else. Never invent page elements. If you can't find a "
          "way forward in two tries, finish with success=false and say exactly where you got stuck.")


class Driver:
    """The browser. PlaywrightDriver in real runs; tests use a fake with the same methods."""

    def open(self, url): ...
    def snapshot(self): ...
    def click(self, target): ...
    def fill(self, target, value): ...
    def choose(self, target, option): ...
    def close(self): ...
    submitted = False


class PlaywrightDriver(Driver):
    def __init__(self, allowed_hosts):
        from playwright.sync_api import sync_playwright
        self.allowed = {h.lower().removeprefix("www.") for h in allowed_hosts}
        self.submitted = False
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._ctx = self._browser.new_context(viewport={"width": 1280, "height": 900})
        self._ctx.route("**/*", self._guard)
        self.page = self._ctx.new_page()

    def _guard(self, route):
        req = route.request
        host = (urlparse(req.url).hostname or "").lower().removeprefix("www.")
        own = host in self.allowed or any(host.endswith("." + h) for h in self.allowed)
        if req.method != "GET" and own:
            self.submitted = True  # it reached the point of sending: stop it here
            return route.abort()
        if req.is_navigation_request() and not own:
            return route.abort()
        return route.continue_()

    def open(self, url):
        self.page.goto(url, wait_until="domcontentloaded", timeout=30000)

    def snapshot(self):
        try:
            tree = self.page.locator("body").aria_snapshot(timeout=10000)
        except Exception:
            tree = self.page.inner_text("body")[:SNAPSHOT_CHARS]
        return f"URL: {self.page.url}\nTitle: {self.page.title()}\n\n{tree}"[:SNAPSHOT_CHARS]

    def _find(self, target):
        p = self.page
        for loc in (p.get_by_role("button", name=target), p.get_by_role("link", name=target), p.get_by_label(target),
                    p.get_by_placeholder(target), p.get_by_text(target, exact=False)):
            try:
                if loc.count():
                    return loc.first
            except Exception:
                continue
        return None

    def _on_site(self):
        host = (urlparse(self.page.url).hostname or "").lower().removeprefix("www.")
        return host in self.allowed or any(host.endswith("." + h) for h in self.allowed)

    def click(self, target):
        el = self._find(target)
        if not el:
            return False, f"Nothing called “{target}” on the page"
        before = self.page.url
        try:
            el.click(timeout=8000)
            self.page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception as exc:
            if not self.submitted:
                return False, f"Couldn't click: {exc.__class__.__name__}"
        if self.submitted:
            return True, "Pressed send (stopped before it went)"
        if not self._on_site():
            try:
                self.page.goto(before, wait_until="domcontentloaded", timeout=30000)
            except Exception:
                pass
            return False, "That leads off the site, so the agent stayed put"
        return True, ""

    def fill(self, target, value):
        el = self._find(target)
        if not el:
            return False, f"No field called “{target}”"
        try:
            el.fill(value, timeout=8000)
            return True, ""
        except Exception as exc:
            return False, f"Couldn't type there: {exc.__class__.__name__}"

    def choose(self, target, option):
        el = self._find(target)
        if not el:
            return False, f"No dropdown called “{target}”"
        try:
            el.select_option(label=option, timeout=8000)
            return True, ""
        except Exception as exc:
            return False, f"Couldn't choose: {exc.__class__.__name__}"

    def close(self):
        for f in (self._ctx.close, self._browser.close, self._pw.stop):
            try:
                f()
            except Exception:
                pass


def _decide(goal, hint, history, snapshot):
    """One step: the model picks a tool. Returns (name, input)."""
    log_text = "\n".join(f"{i + 1}. {s['do']} {s.get('target', '')} {s.get('value', '')} → {'ok' if s['ok'] else 'failed'} {s.get('note', '')}".strip()
                         for i, s in enumerate(history)) or "(nothing yet)"
    prompt = (f"Goal: {goal}\n" + (f"Done looks like: {hint}\n" if hint else "") +
              f"\nSteps so far:\n{log_text}\n\nThe page now:\n{snapshot}")
    resp = ai._client().messages.create(model=conf.get("AI_MODEL_PROFILE"), max_tokens=600, system=SYSTEM, tools=TOOLS,
                                        tool_choice={"type": "any"}, messages=[{"role": "user", "content": prompt}])
    for block in resp.content:
        if block.type == "tool_use":
            return block.name, block.input
    return "finish", {"success": False, "summary": "The AI didn't choose a next step."}


def run(agent_run, driver=None):
    task = agent_run.task
    site = task.site
    hosts = [s.domain for s in site.client_sites]
    agent_run.status = AgentRun.RUNNING
    agent_run.save(update_fields=["status"])
    driver = driver or PlaywrightDriver(hosts)
    steps = []
    try:
        driver.open(site.url)
        for _ in range(MAX_STEPS):
            name, args = _decide(task.goal, task.success_hint, steps, driver.snapshot())
            if name == "finish":
                ok = bool(args.get("success"))
                agent_run.status = AgentRun.PASSED if ok else AgentRun.FAILED
                agent_run.summary = str(args.get("summary", ""))[:1000]
                break
            fn = {"click": driver.click, "fill": driver.fill, "choose": driver.choose}.get(name)
            if not fn:
                steps.append({"do": name, "ok": False, "note": "Unknown step"})
                continue
            vals = [str(args.get("target", ""))[:200]] + ([str(args.get("value", ""))[:200]] if name == "fill" else
                                                         [str(args.get("option", ""))[:200]] if name == "choose" else [])
            ok, note = fn(*vals)
            steps.append({"do": name, "target": vals[0], "value": vals[1] if len(vals) > 1 else "", "ok": ok, "note": note})
            if driver.submitted:
                agent_run.status = AgentRun.PASSED
                agent_run.summary = "Got all the way to sending (Query Rocket stopped it before it went)."
                break
        else:
            agent_run.status = AgentRun.FAILED
            agent_run.summary = f"Didn't finish in {MAX_STEPS} steps. Last step: {steps[-1]['do']} {steps[-1].get('target', '')}." if steps else "Didn't get started."
    except Exception as exc:
        log.exception("agent run %s failed", agent_run.id)
        agent_run.status = AgentRun.ERROR
        agent_run.summary = ai.explain_error(exc) if hasattr(ai, "explain_error") else str(exc)
    finally:
        agent_run.blocked_submit = bool(getattr(driver, "submitted", False))
        agent_run.steps = steps
        agent_run.finished_at = timezone.now()
        agent_run.save()
        try:
            driver.close()
        except Exception:
            pass
    return agent_run
