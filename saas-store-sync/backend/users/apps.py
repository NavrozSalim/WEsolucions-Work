from django.apps import AppConfig


class UsersConfig(AppConfig):
    name = 'users'

    def ready(self):
        from . import vendor_signals  # noqa: F401
        from .token_refresh import install_password_claim
        install_password_claim()
