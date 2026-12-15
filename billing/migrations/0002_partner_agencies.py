from django.db import migrations


def partner_defaults(apps, schema_editor):
    """Cache Copy & SEO is billed as a partner agency (one wholesale invoice); everyone else bills clients directly."""
    Agency = apps.get_model("core", "Agency")
    AgencyBilling = apps.get_model("billing", "AgencyBilling")
    for agency in Agency.objects.all():
        partner = "cache copy" in agency.name.lower()
        AgencyBilling.objects.get_or_create(agency=agency, defaults={"mode": "partner" if partner else "own"})


class Migration(migrations.Migration):
    dependencies = [("billing", "0001_initial"), ("core", "0022_areas_and_team_access")]
    operations = [migrations.RunPython(partner_defaults, migrations.RunPython.noop)]
