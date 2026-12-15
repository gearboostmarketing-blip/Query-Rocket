from django.apps import AppConfig


class LocalRocketConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "localrocket"
    verbose_name = "Local Rocket"

    def ready(self):
        from . import collectors  # noqa: F401  (registers Google Business Profile numbers with Data Rocket)
