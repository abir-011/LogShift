from django.conf import settings
from django.db import models


class InfrastructureMetric(models.Model):
    """
    Stores historical infrastructure resource measurements.
    """

    disk_total_bytes = models.BigIntegerField()
    disk_used_bytes = models.BigIntegerField()
    disk_available_bytes = models.BigIntegerField()
    disk_usage_percent = models.FloatField()

    collected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "infrastructure_metrics"
        ordering = ["-collected_at"]

    def __str__(self):
        return (
            f"Disk usage: {self.disk_usage_percent}% "
            f"at {self.collected_at}"
        )

class UserPreference(models.Model):
    """
    Per-user display settings, edited from Profile settings.
    """

    THEME_LIGHT = "light"
    THEME_DARK = "dark"
    THEME_SYSTEM = "system"

    THEME_CHOICES = [
        (THEME_LIGHT, "Light"),
        (THEME_DARK, "Dark"),
        (THEME_SYSTEM, "Match system"),
    ]

    DEFAULT_THEME = THEME_DARK

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="preference",
    )
    theme = models.CharField(
        max_length=10,
        choices=THEME_CHOICES,
        default=DEFAULT_THEME,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "user_preferences"

    def __str__(self):
        return f"{self.user} preferences"
