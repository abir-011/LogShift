from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        from django.contrib import admin

        from . import lockout  # noqa: F401  (connects its signals)
        from .roles import can_manage_users

        # Django admin is for superadmins only; being "staff" isn't enough.
        admin.site.has_permission = lambda request: can_manage_users(request.user)
