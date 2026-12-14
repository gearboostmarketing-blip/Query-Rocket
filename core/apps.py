from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Query Rocket"

    def ready(self):
        from . import security  # noqa: F401  connects the sign-in record signals
