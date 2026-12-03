from django.conf import settings
from django.db import models


class UserAudit(models.Model):
    """Who changed which account, and how. Never contains passwords."""

    ACTION_CHOICES = [
        ("created", "Created"),
        ("role_changed", "Role changed"),
        ("email_changed", "Email changed"),
        ("deactivated", "Deactivated"),
        ("reactivated", "Reactivated"),
        ("password_reset", "Password reset"),
        ("service_removed", "Service removed"),
    ]

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    actor_username = models.CharField(max_length=150)
    target = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    target_username = models.CharField(max_length=150)
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    detail = models.JSONField(default=dict, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "user_audits"
        ordering = ["-at", "-id"]

    def __str__(self):
        return f"{self.actor_username}: {self.action} {self.target_username}"


class LoginFailure(models.Model):
    """A failed sign-in, kept for a day. See lockout.py."""

    user_key = models.CharField(max_length=64)
    address = models.CharField(max_length=50)
    at = models.DateTimeField()

    class Meta:
        db_table = "login_failures"
        indexes = [models.Index(fields=["address", "at"])]
