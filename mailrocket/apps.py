from django.apps import AppConfig


class MailRocketConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "mailrocket"
    verbose_name = "Mail Rocket"

    def ready(self):
        from . import hooks  # noqa: F401  (subscribes people who opt in, starts automations, feeds the Data hub)
