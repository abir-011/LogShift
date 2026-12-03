from django.db import migrations

NAME = "Backup overdue"


def add_rule(apps, schema_editor):
    apps.get_model("alerts", "AlertRule").objects.get_or_create(
        name=NAME,
        defaults={"kind": "backup_overdue", "severity": "critical", "threshold": 26},
    )


def remove_rule(apps, schema_editor):
    apps.get_model("alerts", "AlertRule").objects.filter(
        name=NAME, kind="backup_overdue", alerts__isnull=True
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("alerts", "0004_backuprecord"),
    ]

    operations = [
        migrations.RunPython(add_rule, remove_rule),
    ]
