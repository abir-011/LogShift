from .roles import ROLE_LABELS, get_role, is_admin_or_above, can_manage_users


def roles(request):
    user = getattr(request, "user", None)
    role = get_role(user)
    return {
        "role_label": ROLE_LABELS.get(role, ""),
        "is_admin_or_above": is_admin_or_above(user),
        "can_manage_users": can_manage_users(user),
    }
