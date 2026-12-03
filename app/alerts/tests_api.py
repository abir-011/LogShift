from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from accounts.roles import ADMIN, set_role

from .models import Alert, AlertEvent, AlertRule, AlertWorkerStatus


class AlertAPITestCase(APITestCase):
    def setUp(self):
        AlertRule.objects.all().delete()
        users = get_user_model()
        self.viewer = users.objects.create_user(username="viewer", password="pw")
        self.manager = users.objects.create_user(username="manager", password="pw")
        set_role(self.manager, ADMIN)
        self.client.force_login(self.viewer)

        self.rule = AlertRule.objects.create(
            name="High error rate", kind=AlertRule.KIND_ERROR_RATE,
            severity="critical", threshold=20,
        )
        self.disk_rule = AlertRule.objects.create(
            name="Disk filling", kind=AlertRule.KIND_DISK_USAGE,
            severity="warning", threshold=85,
        )

    def alert(self, rule=None, scope="payment-service/production", **kwargs):
        rule = rule or self.rule
        values = {
            "rule": rule,
            "scope_key": scope,
            "severity": rule.severity,
            "title": rule.name,
            "summary": "summary",
            "threshold": rule.threshold,
            "observed_value": 30,
            "peak_value": 30,
            "details": {"service_name": scope.split("/")[0], "environment": "production"},
        }
        values.update(kwargs)
        alert = Alert.objects.create(**values)
        AlertEvent.objects.create(alert=alert, kind=AlertEvent.KIND_FIRED)
        return alert


class AlertListTests(AlertAPITestCase):
    def test_requires_sign_in(self):
        self.client.logout()
        self.assertEqual(self.client.get("/api/v1/alerts/").status_code, 403)

    def test_open_alerts_sorted_critical_first_then_firing(self):
        warning = self.alert(rule=self.disk_rule, scope="disk")
        acked = self.alert(scope="auth-service/production", status=Alert.STATUS_ACKNOWLEDGED)
        critical = self.alert()
        self.alert(scope="order-service/production", status=Alert.STATUS_RESOLVED)

        data = self.client.get("/api/v1/alerts/").json()

        self.assertEqual([a["id"] for a in data["results"]], [critical.id, acked.id, warning.id])
        self.assertEqual(data["results"][0]["unit"], "%")

    def test_resolved_and_filters(self):
        self.alert(status=Alert.STATUS_RESOLVED, resolved_at=timezone.now())
        self.alert(scope="auth-service/production", status=Alert.STATUS_RESOLVED,
                   resolved_at=timezone.now())

        data = self.client.get("/api/v1/alerts/", {"status": "resolved", "service": "auth-service"}).json()

        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["scope_key"], "auth-service/production")

    def test_rejects_unknown_status(self):
        self.assertEqual(
            self.client.get("/api/v1/alerts/", {"status": "maybe"}).status_code, 400
        )


class AlertSummaryTests(AlertAPITestCase):
    def test_counts_and_worker_health(self):
        self.alert()
        self.alert(rule=self.disk_rule, scope="disk")
        self.alert(scope="auth-service/production", status=Alert.STATUS_ACKNOWLEDGED)
        worker = AlertWorkerStatus.get()
        worker.last_success_at = timezone.now()
        worker.save()

        data = self.client.get("/api/v1/alerts/summary/").json()

        self.assertEqual(data["open"], 3)
        self.assertEqual(data["firing"], 2)
        self.assertEqual(data["critical"], 1)
        self.assertEqual(data["warning"], 1)
        self.assertEqual(data["acknowledged"], 1)
        self.assertTrue(data["worker"]["healthy"])

    def test_worker_that_never_ran_is_unhealthy(self):
        data = self.client.get("/api/v1/alerts/summary/").json()

        self.assertFalse(data["worker"]["healthy"])
        self.assertIsNone(data["worker"]["last_success_at"])


class AlertActionTests(AlertAPITestCase):
    def post(self, alert, action, note=None, client=None):
        body = {} if note is None else {"note": note}
        return (client or self.client).post(
            f"/api/v1/alerts/{alert.id}/{action}/", body, format="json"
        )

    def test_detail_includes_timeline(self):
        alert = self.alert()

        data = self.client.get(f"/api/v1/alerts/{alert.id}/").json()

        self.assertEqual(data["title"], "High error rate")
        self.assertEqual([e["kind"] for e in data["events"]], ["fired"])
        self.assertEqual(data["events"][0]["label"], "Fired")

    def test_acknowledge_then_resolve_with_note(self):
        alert = self.alert()

        self.assertEqual(self.post(alert, "acknowledge").status_code, 200)
        response = self.post(alert, "resolve", note="Restarted the gateway")

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "resolved")
        self.assertEqual(data["resolved_by"], "viewer")
        self.assertEqual(
            [(e["kind"], e["actor"]) for e in data["events"]],
            [("fired", None), ("acknowledged", "viewer"), ("resolved", "viewer")],
        )
        self.assertEqual(data["events"][-1]["detail"]["note"], "Restarted the gateway")

    def test_conflicting_action_returns_409(self):
        alert = self.alert(status=Alert.STATUS_RESOLVED)

        response = self.post(alert, "acknowledge")

        self.assertEqual(response.status_code, 409)
        self.assertIn("firing", response.json()["error"])

    def test_note_on_resolved_alert_is_allowed(self):
        alert = self.alert(status=Alert.STATUS_RESOLVED)

        self.assertEqual(self.post(alert, "notes", note="Post-mortem linked").status_code, 200)

    def test_empty_or_oversized_note_is_rejected(self):
        alert = self.alert()

        self.assertEqual(self.post(alert, "notes", note="   ").status_code, 409)
        self.assertEqual(self.post(alert, "notes", note="x" * 2001).status_code, 400)

    def test_unknown_action_is_404(self):
        self.assertEqual(self.post(self.alert(), "snooze").status_code, 404)

    def test_actions_enforce_csrf(self):
        alert = self.alert()
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.viewer)

        self.assertEqual(self.post(alert, "acknowledge", client=client).status_code, 403)


class AlertRuleAPITests(AlertAPITestCase):
    def test_viewers_cannot_see_or_edit_rules(self):
        self.assertEqual(self.client.get("/api/v1/alert-rules/").status_code, 403)
        self.assertEqual(
            self.client.patch(f"/api/v1/alert-rules/{self.rule.id}/", {"enabled": False}, format="json").status_code,
            403,
        )

    def test_manager_lists_rules_with_open_counts(self):
        self.alert()
        self.client.force_login(self.manager)

        rules = {r["name"]: r for r in self.client.get("/api/v1/alert-rules/").json()["rules"]}

        self.assertEqual(rules["High error rate"]["open_alerts"], 1)
        self.assertEqual(rules["Disk filling"]["open_alerts"], 0)

    def test_manager_can_toggle_and_change_threshold(self):
        self.client.force_login(self.manager)

        response = self.client.patch(
            f"/api/v1/alert-rules/{self.rule.id}/", {"enabled": False, "threshold": 25}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        self.rule.refresh_from_db()
        self.assertFalse(self.rule.enabled)
        self.assertEqual(self.rule.threshold, 25)

    def test_invalid_threshold_is_rejected(self):
        self.client.force_login(self.manager)

        for value in [0, 150, True, "20"]:
            with self.subTest(value=value):
                response = self.client.patch(
                    f"/api/v1/alert-rules/{self.rule.id}/", {"threshold": value}, format="json"
                )
                self.assertEqual(response.status_code, 400)

    def test_unknown_fields_are_rejected(self):
        self.client.force_login(self.manager)

        response = self.client.patch(
            f"/api/v1/alert-rules/{self.rule.id}/", {"kind": "disk_usage"}, format="json"
        )

        self.assertEqual(response.status_code, 400)


class ResolvePageTests(AlertAPITestCase):
    def test_page_requires_sign_in(self):
        self.client.logout()
        response = self.client.get("/resolve/")
        self.assertEqual(response.status_code, 302)

    def test_viewer_sees_page_without_rules_tab(self):
        response = self.client.get("/resolve/")

        self.assertContains(response, 'id="open-list"')
        self.assertNotContains(response, 'id="tab-rules"')
        self.assertContains(response, 'href="/resolve/" class="nav-item active"')

    def test_manager_sees_rules_tab(self):
        self.client.force_login(self.manager)

        self.assertContains(self.client.get("/resolve/"), 'id="tab-rules"')

    def test_every_page_links_to_resolve_with_a_badge(self):
        for url in ["/", "/infrastructure/", "/resolve/"]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'href="/resolve/"')
                self.assertContains(response, "data-alert-badge")
                self.assertNotContains(response, "COMING SOON")

    def test_overview_has_open_alerts_card(self):
        self.assertContains(self.client.get("/"), 'data-kpi="alerts"')


class AlertRuleCreateTests(AlertAPITestCase):
    def create(self, **data):
        values = {"kind": "error_rate", "name": "New", "severity": "warning", "threshold": 5, **data}
        return self.client.post("/api/v1/alert-rules/", values, format="json")

    def test_viewer_cannot_create(self):
        self.assertEqual(self.create().status_code, 403)

    def test_manager_creates_and_edits(self):
        self.client.force_login(self.manager)
        response = self.create(service_name="auth-service", window_minutes=30, min_events=3)
        self.assertEqual(response.status_code, 201)
        rule = AlertRule.objects.get(name="New")
        self.assertEqual(rule.created_by, self.manager)
        self.assertEqual((rule.service_name, rule.window_minutes), ("auth-service", 30))
        self.assertEqual(self.client.patch(
            f"/api/v1/alert-rules/{rule.id}/", {"window_minutes": 10}, format="json").status_code, 200)

    def test_bad_rules_are_rejected(self):
        self.client.force_login(self.manager)
        for data in [{"kind": "nope"}, {"kind": ["error_rate"]}, {"name": ""}, {"threshold": 0},
                     {"threshold": None}, {"severity": "huge"}, {"window_minutes": 0},
                     {"window_minutes": 999999}, {"min_events": -1}, {"created_by": 1}]:
            with self.subTest(data=data):
                self.assertEqual(self.create(**data).status_code, 400)
