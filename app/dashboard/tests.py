from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from unittest.mock import patch

from rest_framework import status
from rest_framework.test import APITestCase

from .models import InfrastructureMetric


METRICS_URL = "/api/v1/infrastructure/metrics/"

VALID_METRIC = {
    "disk_total_bytes": 1000,
    "disk_used_bytes": 400,
    "disk_available_bytes": 600,
    "disk_usage_percent": 40.0,
}


class HealthCheckTests(TestCase):

    def test_health_reports_connected_database(self):
        response = self.client.get("/health/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["database"], "connected")

    def test_health_reports_unavailable_database(self):
        with patch("dashboard.views.connection.cursor", side_effect=Exception):
            response = self.client.get("/health/")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "unhealthy")


class DashboardPageTests(TestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="viewer",
            password="test-password",
        )

    def test_pages_redirect_anonymous_users_to_login(self):
        for url in ["/", "/infrastructure/"]:
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 302)
                self.assertTrue(response["Location"].startswith("/login/"))

    def test_pages_render_for_signed_in_users(self):
        self.client.force_login(self.user)

        for url in ["/", "/infrastructure/"]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_log_management_page_is_forbidden_for_ordinary_users(self):
        self.client.force_login(self.user)

        response = self.client.get("/administration/logs/")

        self.assertEqual(response.status_code, 403)


@override_settings(LOGSHIFT_MONITORING_API_KEY="test-monitoring-key")
class InfrastructureMetricTests(APITestCase):

    def test_metric_ingestion_requires_monitoring_key(self):
        response = self.client.post(METRICS_URL, VALID_METRIC, format="json")

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(InfrastructureMetric.objects.exists())

    def test_metric_ingestion_rejects_wrong_key(self):
        response = self.client.post(
            METRICS_URL,
            VALID_METRIC,
            format="json",
            HTTP_X_API_KEY="wrong-key",
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(LOGSHIFT_INGEST_API_KEY="test-ingest-key")
    def test_ingest_key_cannot_submit_metrics(self):
        response = self.client.post(
            METRICS_URL,
            VALID_METRIC,
            format="json",
            HTTP_X_API_KEY="test-ingest-key",
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_valid_metric_is_recorded(self):
        response = self.client.post(
            METRICS_URL,
            VALID_METRIC,
            format="json",
            HTTP_X_API_KEY="test-monitoring-key",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(InfrastructureMetric.objects.count(), 1)

    def test_inconsistent_disk_values_are_rejected(self):
        response = self.client.post(
            METRICS_URL,
            {**VALID_METRIC, "disk_available_bytes": 500},
            format="json",
            HTTP_X_API_KEY="test-monitoring-key",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(InfrastructureMetric.objects.exists())

    def test_metric_history_requires_sign_in(self):
        response = self.client.get(METRICS_URL)

        self.assertIn(
            response.status_code,
            (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN),
        )

    def test_metric_history_returns_latest_first(self):
        InfrastructureMetric.objects.create(**VALID_METRIC)
        InfrastructureMetric.objects.create(
            **{**VALID_METRIC, "disk_used_bytes": 500,
               "disk_available_bytes": 500, "disk_usage_percent": 50.0}
        )
        user = get_user_model().objects.create_user(
            username="viewer",
            password="test-password",
        )
        self.client.force_login(user)

        response = self.client.get(METRICS_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data["history"]), 2)
        self.assertEqual(response.data["latest"]["disk_usage_percent"], 50.0)
