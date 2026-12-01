from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from .api import can_manage_alerts


@login_required
def resolve_home(request):
    return render(request, "alerts/resolve.html", {
        "can_manage_alerts": can_manage_alerts(request.user),
    })
