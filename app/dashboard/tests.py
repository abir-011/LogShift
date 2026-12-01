from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from unittest.mock import patch

from rest_framework import status
from rest_framework.test import APITestCase

from .models import InfrastructureMetric, UserPreference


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


APPEARANCE_URL = "/account/appearance/"


class AppearancePreferenceTests(TestCase):

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="viewer",
            password="test-password",
        )

    def test_pages_default_to_dark_theme(self):
        self.client.force_login(self.user)

        response = self.client.get("/")

        self.assertContains(response, 'data-theme="dark"')
        self.assertContains(response, 'data-theme-pref="dark"')
        self.assertContains(response, 'id="profile-chip"')
        self.assertContains(response, 'id="settings-backdrop"')

    def test_saved_theme_is_rendered_on_every_page(self):
        UserPreference.objects.create(user=self.user, theme="light")
        self.client.force_login(self.user)

        for url in ["/", "/infrastructure/"]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'data-theme="light"')
                self.assertContains(response, 'data-theme-pref="light"')

    def test_system_theme_is_resolved_in_the_browser(self):
        UserPreference.objects.create(user=self.user, theme="system")
        self.client.force_login(self.user)

        response = self.client.get("/")

        self.assertContains(response, 'data-theme-pref="system"')
        self.assertContains(response, 'data-theme="dark"')

    def test_pages_load_shared_time_helpers(self):
        self.client.force_login(self.user)

        for url in ["/", "/infrastructure/"]:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), "dashboard/time.js")

    def test_log_explorer_puts_time_first_and_event_id_last(self):
        self.client.force_login(self.user)

        html = self.client.get("/").content.decode()
        headers = [h for h in ["<th>Time", "<th>Level</th>", "<th>Service</th>",
                               "<th>Message</th>", "<th>Event ID</th>"]]

        positions = [html.index(h) for h in headers]
        self.assertEqual(positions, sorted(positions))

    def test_infrastructure_page_has_stale_banner(self):
        self.client.force_login(self.user)

        self.assertContains(self.client.get("/infrastructure/"), 'id="stale-banner"')

    def test_login_page_follows_system_theme(self):
        response = self.client.get("/login/")

        self.assertContains(response, 'data-theme-pref="system"')
        self.assertContains(response, "dashboard/theme.css")
        self.assertNotContains(response, 'id="profile-chip"')

    def test_saving_requires_sign_in(self):
        response = self.client.post(
            APPEARANCE_URL,
            {"theme": "light"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(UserPreference.objects.exists())

    def test_saving_requires_post(self):
        self.client.force_login(self.user)

        self.assertEqual(self.client.get(APPEARANCE_URL).status_code, 405)

    def test_signed_in_user_can_save_theme(self):
        self.client.force_login(self.user)

        response = self.client.post(
            APPEARANCE_URL,
            {"theme": "light"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"theme": "light"})
        self.assertEqual(self.user.preference.theme, "light")

    def test_saving_again_updates_the_same_row(self):
        self.client.force_login(self.user)

        for theme in ["light", "system"]:
            self.client.post(
                APPEARANCE_URL,
                {"theme": theme},
                content_type="application/json",
            )

        self.assertEqual(UserPreference.objects.count(), 1)
        self.assertEqual(UserPreference.objects.get().theme, "system")

    def test_form_encoded_theme_is_accepted(self):
        self.client.force_login(self.user)

        response = self.client.post(APPEARANCE_URL, {"theme": "dark"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(UserPreference.objects.get().theme, "dark")

    def test_unknown_theme_is_rejected(self):
        self.client.force_login(self.user)

        response = self.client.post(
            APPEARANCE_URL,
            {"theme": "purple"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(UserPreference.objects.exists())

    def test_malformed_json_is_rejected(self):
        self.client.force_login(self.user)

        response = self.client.post(
            APPEARANCE_URL,
            "{not json",
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)

    def test_saving_enforces_csrf(self):
        client = self.client_class(enforce_csrf_checks=True)
        client.force_login(self.user)

        response = client.post(
            APPEARANCE_URL,
            {"theme": "light"},
            content_type="application/json",
        )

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
