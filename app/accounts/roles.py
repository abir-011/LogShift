"""
The three LogShift roles.

    Viewer      dashboards, logs and alerts; acknowledge, resolve, add notes
    Admin       + Log Management, create and edit alert rules
    Superadmin  + users and roles, Django admin

A superadmin is a Django superuser, an admin is in the "LogShift Admin"
group, and everyone else who can sign in is a viewer. Every check here is
enforced on the server; templates only use it to hide links.
"""

from django.contrib.auth.models import Group

VIEWER = "viewer"
ADMIN = "admin"
SUPERADMIN = "superadmin"

ROLE_LABELS = {VIEWER: "Viewer", ADMIN: "Admin", SUPERADMIN: "Superadmin"}
ADMIN_GROUP = "LogShift Admin"


def get_role(user):
    """The user's role, or None if they can't sign in."""
    if not (user and user.is_authenticated and user.is_active):
        return None
    return stored_role(user)


def stored_role(user):
    """The role on the account, whether or not it is active."""
    if user.is_superuser:
        return SUPERADMIN
    if any(group.name == ADMIN_GROUP for group in user.groups.all()):
        return ADMIN
    return VIEWER


def is_admin_or_above(user):
    return get_role(user) in (ADMIN, SUPERADMIN)


def can_manage_users(user):
    return get_role(user) == SUPERADMIN


def set_role(user, role):
    """Give the user exactly this role. The caller checks who may do so."""
    if role not in ROLE_LABELS:
        raise ValueError(f"Unknown role: {role}")

    user.is_superuser = user.is_staff = role == SUPERADMIN
    user.save(update_fields=["is_superuser", "is_staff"])

    group, _ = Group.objects.get_or_create(name=ADMIN_GROUP)
    if role == ADMIN:
        user.groups.add(group)
    else:
        user.groups.remove(group)
