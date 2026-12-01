from django.db import migrations

DEFAULT_RULES = [
    {
        "name": "High error rate",
        "kind": "error_rate",
        "severity": "critical",
        "threshold": 20,
        "window_minutes": 5,
        "min_events": 10,
    },
    {
        "name": "Elevated error rate",
        "kind": "error_rate",
        "severity": "warning",
        "threshold": 10,
        "window_minutes": 15,
        "min_events": 20,
    },
    {
        # Matches the dashboard's "Down" status (no heartbeat for 120 s).
        "name": "Service down",
        "kind": "heartbeat_missing",
        "severity": "critical",
        "threshold": 120,
    },
    {
        "name": "Disk filling",
        "kind": "disk_usage",
        "severity": "warning",
        "threshold": 85,
    },
    {
        "name": "Disk almost full",
        "kind": "disk_usage",
        "severity": "critical",
        "threshold": 95,
    },
]


def add_default_rules(apps, schema_editor):
    AlertRule = apps.get_model("alerts", "AlertRule")
    for rule in DEFAULT_RULES:
        AlertRule.objects.get_or_create(name=rule["name"], defaults=rule)


def remove_default_rules(apps, schema_editor):
    AlertRule = apps.get_model("alerts", "AlertRule")
    AlertRule.objects.filter(
        name__in=[rule["name"] for rule in DEFAULT_RULES],
        alerts__isnull=True,
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("alerts", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(add_default_rules, remove_default_rules),
    ]
