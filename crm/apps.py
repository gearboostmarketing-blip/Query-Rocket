from django.apps import AppConfig


class CrmConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "crm"
    verbose_name = "Lead Rocket"

    def ready(self):
        from . import hooks  # noqa: F401  (connects to Data's "new activity" signal)
