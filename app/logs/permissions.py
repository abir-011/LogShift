from rest_framework.permissions import BasePermission

from accounts.roles import is_admin_or_above


def can_manage_logs(user):
    """Return whether a user may access destructive log management."""

    return is_admin_or_above(user)


class CanManageLogs(BasePermission):
    message = "You do not have permission to manage logs."

    def has_permission(self, request, view):
        return can_manage_logs(request.user)
