from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from django.db import IntegrityError
from django.db import transaction
from django.db.models import Count, Q
from .models import LogEvent, Service
from .kpis import compute_kpis
from .volume import volume_series
from django.utils import timezone
from datetime import timedelta
from .serializers import (
    LogEventSerializer,
    LogQuerySerializer,
    HeartbeatSerializer,
)
from rest_framework.pagination import PageNumberPagination
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated, AllowAny
from .authentication import LogShiftAPIKeyAuthentication

class LogPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100

    def get_paginated_response(self, data):
        return Response({
            "count": self.page.paginator.count,
            "next": self.get_next_link(),
            "previous": self.get_previous_link(),
            "page_size": self.get_page_size(self.request),
            "results": data,
        })


class LogIngestView(APIView):
    throttle_scope = "log_ingest"

    def get_throttles(self):
        # Dashboard queries get their own, more generous limit so that
        # filtering and paging do not compete with the ingestion limit.
        if self.request.method == "GET":
            self.throttle_scope = "log_query"

        return super().get_throttles()

    def get_authenticators(self):
        if self.request.method == "POST":
            return [LogShiftAPIKeyAuthentication()]

        return [SessionAuthentication()]

    def get_permissions(self):
        if self.request.method == "POST":
            return [AllowAny()]

        return [IsAuthenticated()]

    def post(self, request):
        serializer = LogEventSerializer(data=request.data)

        if serializer.is_valid():
            try:
                log_event = serializer.save()

                return Response(
                    {
                        "message": "Log event ingested successfully.",
                        "event_id": log_event.event_id,
                    },
                    status=status.HTTP_201_CREATED,
                )

            except IntegrityError:
                return Response(
                    {"error": "Duplicate event_id."},
                    status=status.HTTP_409_CONFLICT,
                )

        return Response(
            serializer.errors,
            status=status.HTTP_400_BAD_REQUEST,
        )

    def get(self, request):
        logs = LogEvent.objects.all()

        query_serializer = LogQuerySerializer(data=request.query_params)
        query_serializer.is_valid(raise_exception=True)
        params = query_serializer.validated_data

        if service_name := params.get("service_name"):
            logs = logs.filter(service_name=service_name)

        if level := params.get("level"):
            logs = logs.filter(level=level)

        if environment := params.get("environment"):
            logs = logs.filter(environment=environment)

        if search := params.get("search"):
            logs = logs.filter(
                Q(message__icontains=search)
                | Q(event_id__icontains=search)
                | Q(service_name__icontains=search)
                | Q(event_type__icontains=search)
                | Q(operation__icontains=search)
                | Q(message_template__icontains=search)
                | Q(correlation__trace_id__icontains=search)
                | Q(correlation__request_id__icontains=search)
                | Q(correlation__span_id__icontains=search)
                | Q(correlation__parent_span_id__icontains=search)
            )

        if start_time := params.get("start_time"):
            logs = logs.filter(timestamp__gte=start_time)

        if end_time := params.get("end_time"):
            logs = logs.filter(timestamp__lte=end_time)

        paginator = LogPagination()
        page = paginator.paginate_queryset(logs, request)

        serializer = LogEventSerializer(page, many=True)

        return paginator.get_paginated_response(serializer.data)


class BatchLogIngestView(APIView):
    authentication_classes = [LogShiftAPIKeyAuthentication]
    permission_classes = [AllowAny]
    throttle_scope = "log_batch"

    def post(self, request):
        logs = request.data.get("logs")

        if not isinstance(logs, list) or not logs:
            return Response(
                {"error": "'logs' must be a non-empty list."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = LogEventSerializer(data=logs, many=True)

        if not serializer.is_valid():
            return Response(
                {"errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                events = serializer.save()

            return Response(
                {
                    "message": "Batch ingested successfully.",
                    "count": len(events),
                    "event_ids": [event.event_id for event in events],
                },
                status=status.HTTP_201_CREATED,
            )

        except IntegrityError:
            return Response(
                {"error": "One or more event IDs already exist."},
                status=status.HTTP_409_CONFLICT,
            )


class LogDetailView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, event_id):
        try:
            log = LogEvent.objects.get(event_id=event_id)

        except LogEvent.DoesNotExist:
            return Response(
                {"error": "Log event not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = LogEventSerializer(log)

        return Response(serializer.data)


class LogStatsView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        now = timezone.now()

        time_range = request.query_params.get("time_range", "24h")
        level = request.query_params.get("level")
        service = request.query_params.get("service")
        environment = request.query_params.get("environment")

        time_ranges = {
            "1h": timedelta(hours=1),
            "24h": timedelta(hours=24),
            "7d": timedelta(days=7),
        }

        if time_range not in time_ranges:
            return Response(
                {"error": "Invalid time_range. Use 1h, 24h, or 7d."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        start_time = now - time_ranges[time_range]

        logs = LogEvent.objects.filter(
            timestamp__gte=start_time,
            timestamp__lte=now,
        )

        if level:
            level = level.upper()

            if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
                return Response(
                    {
                        "error": (
                            "Invalid level. Use DEBUG, INFO, WARNING, "
                            "ERROR or CRITICAL."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            logs = logs.filter(level=level)

        if service:
            logs = logs.filter(service_name=service)

        if environment:
            logs = logs.filter(environment=environment)

        logs_over_time, bucket_minutes = volume_series(
            start_time,
            now,
            time_range,
            service=service or None,
            environment=environment or None,
            level=level or None,
        )

        total_logs = logs.count()

        # CRITICAL events are errors too; logs_by_level keeps them separate.
        error_count = logs.filter(level__in=["ERROR", "CRITICAL"]).count()
        warning_count = logs.filter(level="WARNING").count()

        logs_by_level = (
            logs
            .values("level")
            .annotate(count=Count("id"))
            .order_by("level")
        )

        logs_by_service = (
            logs
            .values("service_name")
            .annotate(count=Count("id"))
            .order_by("service_name")
        )

        return Response({
            "total_logs": total_logs,
            "error_count": error_count,
            "warning_count": warning_count,
            "logs_by_level": list(logs_by_level),
            "logs_by_service": list(logs_by_service),
            "logs_over_time": logs_over_time,
            "bucket_minutes": bucket_minutes,
            # Golden signals for the header cards. They ignore the level
            # filter on purpose; see logs/kpis.py.
            "kpis": compute_kpis(
                now,
                time_ranges[time_range],
                service=service or None,
                environment=environment or None,
            ),
        })



class ServiceListView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]

    # Per-service activity shown on the Service Health cards.
    RECENT_WINDOW = timedelta(minutes=15)

    def get(self, request):
        services = Service.objects.all()
        now = timezone.now()

        recent = {
            (row["service_name"], row["environment"]): row
            for row in (
                LogEvent.objects
                .filter(timestamp__gte=now - self.RECENT_WINDOW, timestamp__lte=now)
                .values("service_name", "environment")
                .annotate(
                    total=Count("id"),
                    errors=Count("id", filter=Q(level__in=["ERROR", "CRITICAL"])),
                )
            )
        }

        service_data = []

        for service in services:
            activity = recent.get(
                (service.service_name, service.environment),
                {"total": 0, "errors": 0},
            )

            service_data.append({
                "service_name": service.service_name,
                "environment": service.environment,
                "service_version": service.service_version,
                "status": service.status,
                "last_heartbeat": service.last_heartbeat,
                "last_activity": service.last_activity,
                "recent_window_minutes": int(self.RECENT_WINDOW.total_seconds() // 60),
                "recent_events": activity["total"],
                "recent_errors": activity["errors"],
                "recent_error_rate": (
                    round(activity["errors"] / activity["total"] * 100, 1)
                    if activity["total"] else None
                ),
            })

        environments = list(
            LogEvent.objects
            .exclude(environment="")
            .values_list("environment", flat=True)
            .distinct()
            .order_by("environment")
        )

        # Names to filter by: monitored services, and any that still have logs.
        names = set(services.values_list("service_name", flat=True))
        names.update(
            LogEvent.objects.order_by().values_list("service_name", flat=True).distinct()
        )

        return Response({
            "services": service_data,
            "service_names": sorted(names - {""}),
            "environments": environments,
        })


class ServiceHeartbeatView(APIView):
    authentication_classes = [LogShiftAPIKeyAuthentication]
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = HeartbeatSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data

        service, created = Service.objects.update_or_create(
            service_name=data["service_name"],
            environment=data["environment"],
            defaults={
                "service_version": data["service_version"],
                "last_heartbeat": timezone.now(),
            },
        )

        return Response(
            {
                "message": "Heartbeat received successfully.",
                "service_name": service.service_name,
                "environment": service.environment,
                "created": created,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )