from django.apps import AppConfig


class ListingsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'listings'
    verbose_name = 'Managed store listings & orders'

    def ready(self):
        from . import vendor_signals  # noqa: F401
