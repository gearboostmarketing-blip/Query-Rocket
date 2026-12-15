from django import forms

from .models import Site


class SiteForm(forms.ModelForm):
    client_name = forms.CharField(
        label="Client", required=False, max_length=200,
        help_text="The business this site belongs to. For a second site of the same business (like its shop), pick the same client. Leave empty to use the site name.",
        widget=forms.TextInput(attrs={"list": "client-names", "placeholder": "Same as the site name"}))
    agency = forms.ModelChoiceField(label="Agency", required=False, queryset=None, empty_label="No agency",
                                    help_text="Only used when this creates a new client.")
    plan = forms.ModelChoiceField(label="Marketing plan", required=False, queryset=None, empty_label="Set it up later",
                                  help_text="Only used when this creates a new client. You can tailor it afterwards.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from . import conf
        from .models import Agency, PlanTemplate
        self.fields["max_pages"].initial = conf.get("CRAWL_MAX_PAGES")
        self.fields["agency"].queryset = Agency.objects.all()
        self.fields["plan"].queryset = PlanTemplate.objects.filter(active=True)

    def save(self, commit=True):
        from .models import Client
        site = super().save(commit=commit)
        if not commit:
            return site
        name = " ".join((self.cleaned_data.get("client_name") or "").split())[:200]
        client = Client.objects.filter(name=name).first() if name else None
        new_client = client is None
        if new_client:
            client = Client.objects.create(name=Client.unique_name(name or site.name), agency=self.cleaned_data.get("agency"),
                                           main_site=site)
        site.client = client
        if client.sites.exists():
            site.seo_tier = client.main.seo_tier  # one plan per client
        site.save(update_fields=["client", "seo_tier"])
        if new_client and self.cleaned_data.get("plan"):
            from . import plans
            plans.apply_template(client, self.cleaned_data["plan"])
        return site

    class Meta:
        model = Site
        fields = ["name", "url", "max_pages"]
        labels = {"name": "Site name", "url": "Homepage URL", "max_pages": "Page limit"}
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Mountain View Farm & Garden"}),
            "url": forms.URLInput(attrs={"placeholder": "https://example.com/"}),
        }

    def clean_url(self):
        url = self.cleaned_data["url"].strip()
        if not url.endswith("/") and url.count("/") <= 2:
            url += "/"
        return url


def _lines(text):
    return [l.strip() for l in (text or "").splitlines() if l.strip()]


class ProfileForm(forms.Form):
    business_name = forms.CharField(required=False)
    business_type = forms.CharField(required=False, help_text="Plain words, e.g. auto repair shop")
    schema_type = forms.CharField(required=False, help_text="schema.org type, e.g. AutoRepair, Bakery, LocalBusiness")
    is_local_business = forms.BooleanField(required=False, label="Serves customers locally")
    phone = forms.CharField(required=False)
    email = forms.CharField(required=False)
    address = forms.CharField(required=False)
    hours = forms.CharField(required=False)
    services = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 5}), help_text="One per line")
    service_areas = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 4}), help_text="One per line")
    audience = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    brand_voice = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    LIST_FIELDS = ("services", "service_areas")

    @classmethod
    def from_profile(cls, profile):
        initial = dict(profile or {})
        for f in cls.LIST_FIELDS:
            initial[f] = "\n".join(initial.get(f) or [])
        return cls(initial=initial)

    def to_profile(self, existing):
        profile = dict(existing or {})
        for key, value in self.cleaned_data.items():
            profile[key] = _lines(value) if key in self.LIST_FIELDS else (value if value != "" else None)
        profile["is_local_business"] = self.cleaned_data["is_local_business"]
        return profile


# ---------------------------------------------------------------- Settings page

# Suggested models for each job, best fit first. Provider lists change often: check each provider's
# models page when updating (last checked Dec 2026). "Other" still takes any model name.
MODEL_PICKS = {
    "claude": [("claude-haiku-5-5", "Haiku 5.5", "fast, lowest cost"),
               ("claude-sonnet-5-5", "Sonnet 5.5", "better writing, mid cost"),
               ("claude-opus-5-5", "Opus 5.5", "top quality, higher cost"),
               ("claude-fable-5-2", "Fable 5.2", "most capable, highest cost")],
    "openai": [("gpt-6-luna", "GPT-6 Luna", "lowest cost"),
               ("gpt-6.1-terra", "GPT-6.1 Terra", "fast, good all-rounder"),
               ("gpt-6.2-sol", "GPT-6.2 Sol", "closest to ChatGPT's best answers"),
               ("gpt-5.5", "GPT-5.5", "older")],
    "perplexity": [("sonar", "Sonar", "what most Perplexity users get"), ("sonar-pro", "Sonar Pro", "deeper answers, costs more")],
    "gemini": [("gemini-3.6-flash", "Gemini 3.6 Flash", "what most Gemini users get"),
               ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite", "lowest cost"),
               ("gemini-3.8-flash", "Gemini 3.8 Flash", "most capable Flash")],
}


class ModelSelect(forms.Widget):
    """A dropdown of suggested models (with what each is good for), the default, and "Other" for any name."""

    def __init__(self, family, recommended="", attrs=None):
        super().__init__(attrs)
        self.family, self.recommended, self.default = family, recommended, ""

    def value_from_datadict(self, data, files, name):
        pick = data.get(name, "")
        return (data.get(f"{name}__other") or "").strip() if pick == "__other" else pick

    def value_omitted_from_data(self, data, files, name):
        return name not in data

    def render(self, name, value, attrs=None, renderer=None):
        from django.utils.html import format_html, format_html_join
        value = (value or "").strip()
        picks = MODEL_PICKS[self.family]
        known = {m for m, _, _ in picks}
        default_label = next((f"{n}" for m, n, _ in picks if m == self.default), self.default)
        opts = [("", f"Default ({default_label})" if self.default else "Default", value == "")]
        for m, n, note in picks:
            opts.append((m, f"{n} · {note}" + (" · recommended" if m == self.recommended else ""), value == m))
        other = bool(value) and value not in known
        opts.append(("__other", "Other model name…", other))
        aid = (attrs or {}).get("id", f"id_{name}")
        options = format_html_join("", '<option value="{}"{}>{}</option>',
                                   ((v, " selected" if sel else "", label) for v, label, sel in opts))
        return format_html(
            '<select name="{}" id="{}" data-model-pick>{}</select>'
            '<input type="text" name="{}__other" value="{}" placeholder="Exact model name" class="model-other"{}>',
            name, aid, options, name, value if other else "", "" if other else format_html(" hidden"))


class _Section(forms.Form):
    """Blank means 'use .env'. Secret fields are never shown back; blank keeps the saved one."""
    section = forms.CharField(widget=forms.HiddenInput)


class AISettingsForm(_Section):
    anthropic_key = forms.CharField(required=False, label="Anthropic API key",
                                    widget=forms.PasswordInput(attrs={"autocomplete": "off", "placeholder": "sk-ant-…"}))
    clear_anthropic_key = forms.BooleanField(required=False, label="Remove the saved key (go back to .env)")
    ai_model_profile = forms.CharField(required=False, label="Writing and review",
                                       widget=ModelSelect("claude", "claude-sonnet-5-5"),
                                       help_text="Writes fixes, reports and checks each other's work. Most of the cost.")
    ai_model_classify = forms.CharField(required=False, label="Sorting pages",
                                        widget=ModelSelect("claude", "claude-haiku-5-5"),
                                        help_text="Quick labelling jobs. The cheapest model is plenty.")


class GoogleSettingsForm(_Section):
    google_client_id = forms.CharField(required=False, label="OAuth client ID")
    google_client_secret = forms.CharField(required=False, label="OAuth client secret",
                                           widget=forms.PasswordInput(attrs={"autocomplete": "off"}))
    pagespeed_key = forms.CharField(required=False, label="PageSpeed Insights API key (optional)",
                                    help_text="Raises Google's limit for mobile speed tests. Leave blank to keep the saved one.",
                                    widget=forms.PasswordInput(attrs={"autocomplete": "off"}))


class EmailSettingsForm(_Section):
    inbound_email_domain = forms.CharField(required=False, max_length=200, label="Replies domain (optional)",
                                           help_text="A subdomain set up for Amazon SES receiving, e.g. replies.gearboostmarketing.com. "
                                                     "Customers' email replies then land on the lead, stop follow-ups, and are forwarded to the business")
    report_email_to = forms.CharField(required=False, label="Weekly report goes to",
                                      help_text="Email addresses, separated by commas")
    email_from = forms.CharField(required=False, label="Sent from",
                                 help_text="e.g. Query Rocket <reports@gearboostmarketing.com>. Use the domain you verified with your provider.")
    email_provider = forms.ChoiceField(required=False, label="Send with", choices=[
        ("", "Use .env setting"), ("google", "Your Google account (Gmail)"), ("postmark", "Postmark (API)"), ("mailgun", "Mailgun (API, US region)"),
        ("mailgun_eu", "Mailgun (API, EU region)"), ("resend", "Resend (API)"), ("sendgrid", "SendGrid (API)"),
        ("smtp", "SMTP server (fields below)")],
        help_text="Google and the API providers send over HTTPS, so they work on DigitalOcean, which blocks SMTP ports.")
    email_api_key = forms.CharField(required=False, label="Provider API key (not needed for Google)",
                                    widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
                                    help_text="Postmark: the Server API Token. Mailgun: a sending API key. Leave blank to keep the saved one.")
    smtp_host = forms.CharField(required=False, label="SMTP server (SMTP only)", help_text="e.g. smtp.gmail.com")
    smtp_port = forms.IntegerField(required=False, min_value=1, max_value=65535, label="Port")
    smtp_user = forms.CharField(required=False, label="SMTP username")
    smtp_password = forms.CharField(required=False, label="SMTP password",
                                    widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
                                    help_text="For Gmail, an app password (Google Account, Security, App passwords)")
    smtp_tls = forms.BooleanField(required=False, label="Use TLS (leave on for port 587)")

    def clean_report_email_to(self):
        from django.core.validators import validate_email
        raw = self.cleaned_data["report_email_to"]
        emails = [e.strip() for e in raw.split(",") if e.strip()]
        for e in emails:
            try:
                validate_email(e)
            except forms.ValidationError:
                raise forms.ValidationError(f"{e} isn't an email address.")
        return ", ".join(emails)


class MapsSettingsForm(_Section):
    google_maps_key = forms.CharField(required=False, label="Google Maps API key",
                                      widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
                                      help_text="Google Cloud, APIs & Services: enable Places API (New), then create an API key")
    serp_key = forms.CharField(required=False, label="Serper.dev API key (Google results)",
                               widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
                               help_text="For Copy Rocket's briefs: the top Google results for a keyword. About $1 per 1,000 searches")


class EnginesSettingsForm(_Section):
    openai_key = forms.CharField(required=False, label="OpenAI API key (ChatGPT)", widget=forms.PasswordInput(attrs={"autocomplete": "off"}))
    perplexity_key = forms.CharField(required=False, label="Perplexity API key", widget=forms.PasswordInput(attrs={"autocomplete": "off"}))
    gemini_key = forms.CharField(required=False, label="Gemini API key", widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
                                 help_text="Google AI Studio. Claude uses your Anthropic key above.")
    openai_model = forms.CharField(required=False, label="ChatGPT model", widget=ModelSelect("openai", "gpt-6.2-sol"))
    perplexity_model = forms.CharField(required=False, label="Perplexity model", widget=ModelSelect("perplexity", "sonar"))
    gemini_model = forms.CharField(required=False, label="Gemini model", widget=ModelSelect("gemini", "gemini-3.6-flash"))
    ai_visibility_runs = forms.IntegerField(required=False, min_value=1, max_value=5, label="Times to ask each question",
                                            help_text="Answers vary; 2 or 3 gives a fair picture")


class CrawlSettingsForm(_Section):
    crawl_interval_days = forms.IntegerField(required=False, min_value=1, max_value=60, label="Recrawl every (days)")
    crawl_delay_seconds = forms.FloatField(required=False, min_value=0, max_value=10, label="Pause between pages (seconds)",
                                           help_text="Higher is gentler on client servers")
    default_max_pages = forms.IntegerField(required=False, min_value=10, max_value=20000, label="Page limit for new sites")
    fix_max_per_run = forms.IntegerField(required=False, min_value=1, max_value=500, label="Most new fixes per run",
                                         help_text="Caps AI spend per site per run")


def area_field():
    from .areas import AREAS, DEFAULT_CLIENT_AREAS
    return forms.MultipleChoiceField(
        choices=[(a.key, a.label) for a in AREAS if a.built], required=False, initial=list(DEFAULT_CLIENT_AREAS),
        widget=forms.CheckboxSelectMultiple, label="Areas they can open",
        help_text="Owners always see everything. Only owners can change this.")


class AddUserForm(forms.Form):
    username = forms.CharField(max_length=150)
    email = forms.EmailField(required=False)
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), min_length=10,
                               help_text="At least 10 characters. They can change it on their Account page.")
    is_staff = forms.BooleanField(required=False, label="Can change settings and add people")
    areas = area_field()

    def clean_username(self):
        from django.contrib.auth.models import User
        u = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=u).exists():
            raise forms.ValidationError("That username is taken.")
        return u


class InviteForm(forms.Form):
    email = forms.EmailField()
    name = forms.CharField(required=False, max_length=150, label="Name (optional)")
    is_staff = forms.BooleanField(required=False, label="Can change settings and invite people")
    areas = area_field()

    def clean_email(self):
        from django.contrib.auth.models import User
        e = self.cleaned_data["email"].strip()
        if User.objects.filter(email__iexact=e, is_active=True).exists():
            raise forms.ValidationError("Someone on the team already uses that email.")
        return e


class TeamEditForm(forms.Form):
    first_name = forms.CharField(required=False, max_length=150, label="First name")
    last_name = forms.CharField(required=False, max_length=150, label="Last name")
    email = forms.EmailField(required=False)
    is_staff = forms.BooleanField(required=False, label="Can change settings and invite people")
    areas = area_field()

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_email(self):
        from django.contrib.auth.models import User
        e = self.cleaned_data["email"].strip()
        if e and User.objects.filter(email__iexact=e, is_active=True).exclude(id=getattr(self.user, "id", None)).exists():
            raise forms.ValidationError("Someone else on the team already uses that email.")
        return e


class JoinForm(forms.Form):
    first_name = forms.CharField(max_length=150, label="First name")
    last_name = forms.CharField(required=False, max_length=150, label="Last name")
    username = forms.CharField(max_length=150, help_text="What you'll log in with.")
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), min_length=10,
                               help_text="At least 10 characters.")
    password2 = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), label="Password again")

    def clean_username(self):
        from django.contrib.auth.models import User
        from django.contrib.auth.validators import UnicodeUsernameValidator
        u = self.cleaned_data["username"].strip()
        UnicodeUsernameValidator()(u)
        if User.objects.filter(username__iexact=u).exists():
            raise forms.ValidationError("That username is taken. Try another.")
        return u

    def clean(self):
        from django.contrib.auth.password_validation import validate_password
        d = super().clean()
        p = d.get("password")
        if p and d.get("password2") != p:
            self.add_error("password2", "The two passwords don't match.")
        elif p:
            try:
                validate_password(p)
            except forms.ValidationError as e:
                self.add_error("password", e)
        return d


class AccountForm(forms.Form):
    first_name = forms.CharField(required=False, max_length=150)
    last_name = forms.CharField(required=False, max_length=150)
    email = forms.EmailField(required=False)
    weekly_report = forms.BooleanField(required=False, label="Email me the Monday report")
