from django.apps import AppConfig


class SocialConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "social"
    verbose_name = "Post Rocket"

    def ready(self):
        from . import collectors  # noqa: F401
