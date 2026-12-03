from django.db import transaction
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.api import CanManageUsers
from accounts.models import UserAudit
from alerts import engine
from alerts.models import Alert, AlertRule

from .models import Service


class CanRemoveServices(CanManageUsers):
    message = "Only a superadmin can remove a service."


class ServiceRemoveView(APIView):
    """
    Stop monitoring a retired service. Its logs are kept, and it comes back
    by itself if it sends a heartbeat again.
    """

    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated, CanRemoveServices]
    throttle_scope = "log_query"

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        name, environment = data.get("service_name"), data.get("environment")

        if not all(isinstance(value, str) and value for value in (name, environment)):
            return Response(
                {"error": "service_name and environment are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            service = (
                Service.objects.select_for_update()
                .filter(service_name=name, environment=environment)
                .first()
            )
            if service is None:
                return Response(
                    {"error": "This service is already gone."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            # Also checked here: it may have recovered since the page loaded.
            if service.status != "Down":
                return Response(
                    {"error": "Only a service that is down can be removed."},
                    status=status.HTTP_409_CONFLICT,
                )

            last_heartbeat = service.last_heartbeat
            service.delete()

            alerts = Alert.objects.select_for_update().filter(
                rule__kind=AlertRule.KIND_HEARTBEAT_MISSING,
                scope_key=f"{name}/{environment}",
                status__in=Alert.OPEN_STATUSES,
            )
            resolved = [
                engine.resolve(alert, request.user, note="Service removed from monitoring.")
                for alert in alerts
            ]

            UserAudit.objects.create(
                actor=request.user,
                actor_username=request.user.username,
                target_username=name,
                action="service_removed",
                detail={
                    "environment": environment,
                    "last_heartbeat": last_heartbeat.isoformat(),
                },
            )

        return Response({"ok": True, "resolved_alerts": len(resolved)})
