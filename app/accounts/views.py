from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from .roles import can_manage_users


@login_required
def users_home(request):
    if not can_manage_users(request.user):
        raise PermissionDenied
    return render(request, "accounts/users.html")
