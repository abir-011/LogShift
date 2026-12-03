from django.db import migrations
from django.db.models import Q

ADMIN_GROUP = "LogShift Admin"


def map_accounts(apps, schema_editor):
    """
    Superusers are already superadmins. Staff who could manage logs or alert
    rules keep those abilities by becoming admins. Everyone else is a viewer.
    """
    Group = apps.get_model("auth", "Group")
    User = apps.get_model("auth", "User")
    group, _ = Group.objects.get_or_create(name=ADMIN_GROUP)

    codenames = ["delete_logevent", "change_alertrule"]
    for user in User.objects.filter(is_staff=True, is_superuser=False).filter(
        Q(user_permissions__codename__in=codenames)
        | Q(groups__permissions__codename__in=codenames)
    ).distinct():
        user.groups.add(group)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]
    operations = [migrations.RunPython(map_accounts, migrations.RunPython.noop)]
