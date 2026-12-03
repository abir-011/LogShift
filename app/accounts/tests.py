from datetime import timedelta
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from .lockout import unlock
from .models import LoginFailure, UserAudit
from .roles import ADMIN, SUPERADMIN, VIEWER, get_role, set_role, stored_role

User = get_user_model()
PASSWORD = "correct-horse-battery-9"


class AccountsTestCase(APITestCase):
    def setUp(self):
        self.viewer = User.objects.create_user("viewer", password=PASSWORD)
        self.admin = User.objects.create_user("admin1", password=PASSWORD)
        set_role(self.admin, ADMIN)
        self.root = User.objects.create_superuser("root", password=PASSWORD)
        self.client.force_login(self.root)

    def patch(self, user, **data):
        return self.client.patch(f"/api/v1/users/{user.id}/", data, format="json")

    def create(self, **data):
        values = {"username": "newbie", "password": PASSWORD, "role": VIEWER, **data}
        return self.client.post("/api/v1/users/", values, format="json")


class RoleAccessTests(AccountsTestCase):
    def test_pages_by_role(self):
        # (viewer, admin, superadmin); Django admin redirects to its login.
        expected = {
            "/": (200, 200, 200),
            "/resolve/": (200, 200, 200),
            "/administration/logs/": (403, 200, 200),
            "/api/v1/admin/logs/summary/": (403, 200, 200),
            "/api/v1/alert-rules/": (403, 200, 200),
            "/administration/users/": (403, 403, 200),
            "/api/v1/users/": (403, 403, 200),
            "/api/v1/users/audit/": (403, 403, 200),
            "/admin/": (302, 302, 200),
        }
        for url, codes in expected.items():
            for user, code in zip((self.viewer, self.admin, self.root), codes):
                with self.subTest(url=url, user=user.username):
                    self.client.force_login(user)
                    self.assertEqual(self.client.get(url).status_code, code)

    def test_sidebar_links_by_role(self):
        for user, logs, users in [(self.viewer, False, False), (self.admin, True, False), (self.root, True, True)]:
            for url in ["/", "/infrastructure/", "/resolve/"]:
                with self.subTest(user=user.username, url=url):
                    self.client.force_login(user)
                    html = self.client.get(url).content.decode()
                    self.assertEqual('href="/administration/logs/"' in html, logs)
                    self.assertEqual('href="/administration/users/"' in html, users)

    def test_non_superadmins_cannot_write_users(self):
        for user in [self.viewer, self.admin]:
            self.client.force_login(user)
            self.assertEqual(self.create().status_code, 403)
            self.assertEqual(self.patch(user, role=SUPERADMIN).status_code, 403)
            self.assertEqual(self.client.post(
                f"/api/v1/users/{self.root.id}/password/", {"password": PASSWORD}, format="json"
            ).status_code, 403)
        self.assertFalse(User.objects.filter(username="newbie").exists())

    def test_staff_flag_alone_gives_no_access(self):
        staff = User.objects.create_user("staff", password=PASSWORD, is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get("/admin/").status_code, 302)
        self.assertEqual(self.client.get("/administration/logs/").status_code, 403)

    def test_anonymous_is_refused(self):
        self.client.logout()
        self.assertEqual(self.client.get("/administration/users/").status_code, 302)
        self.assertEqual(self.client.get("/api/v1/users/").status_code, 403)

    def test_users_are_not_editable_in_django_admin(self):
        self.assertEqual(self.client.get("/admin/auth/user/").status_code, 404)

    def test_csrf_is_enforced(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.root)
        self.assertEqual(client.post("/api/v1/users/", {}, format="json").status_code, 403)


class UserManagementTests(AccountsTestCase):
    def test_create_each_role(self):
        for role in [VIEWER, ADMIN, SUPERADMIN]:
            response = self.create(username=f"new-{role}", role=role)
            self.assertEqual(response.status_code, 201)
            self.assertNotIn("password", response.json())
            user = User.objects.get(username=f"new-{role}")
            self.assertEqual(get_role(user), role)
            self.assertTrue(user.check_password(PASSWORD))

    def test_create_rejects_bad_input(self):
        for data in [{"username": ""}, {"username": "VIEWER"}, {"username": "a b"},
                     {"email": "nope"}, {"role": "owner"}, {"password": "123"},
                     {"password": ""}, {"is_superuser": True}, {"role": ["admin"]}]:
            with self.subTest(data=data):
                self.assertEqual(self.create(**data).status_code, 400)

    def test_promote_and_demote(self):
        self.assertEqual(self.patch(self.viewer, role=ADMIN).status_code, 200)
        self.assertEqual(stored_role(User.objects.get(pk=self.viewer.pk)), ADMIN)
        self.assertEqual(self.patch(self.viewer, role=SUPERADMIN).status_code, 200)
        self.assertEqual(self.patch(self.viewer, role=VIEWER).status_code, 200)
        user = User.objects.get(pk=self.viewer.pk)
        self.assertFalse(user.is_staff or user.is_superuser or user.groups.exists())

    def test_last_superadmin_is_protected(self):
        self.assertEqual(self.patch(self.root, role=VIEWER).status_code, 409)
        self.assertEqual(self.patch(self.root, is_active=False).status_code, 409)
        # An inactive superadmin doesn't count as another one.
        User.objects.create_superuser("gone", password=PASSWORD, is_active=False)
        response = self.patch(self.root, role=ADMIN)
        self.assertIn("last active superadmin", response.json()["error"])

    def test_cannot_demote_yourself_even_with_another_superadmin(self):
        other = User.objects.create_superuser("root2", password=PASSWORD)
        self.assertEqual(self.patch(self.root, role=VIEWER).status_code, 409)
        self.assertEqual(self.patch(other, role=VIEWER).status_code, 200)

    def test_deactivation_ends_sessions_and_blocks_sign_in(self):
        session = APIClient()
        self.assertTrue(session.login(username="viewer", password=PASSWORD))
        self.assertEqual(self.patch(self.viewer, is_active=False).status_code, 200)
        self.assertEqual(session.get("/").status_code, 302)
        self.assertFalse(session.login(username="viewer", password=PASSWORD))
        self.assertEqual(self.patch(self.viewer, is_active=True).status_code, 200)
        self.assertTrue(session.login(username="viewer", password=PASSWORD))

    def test_password_reset_signs_the_person_out(self):
        session = APIClient()
        session.login(username="viewer", password=PASSWORD)
        url = f"/api/v1/users/{self.viewer.id}/password/"
        self.assertEqual(self.client.post(url, {"password": "123"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(url, {"password": "another-Long-pass-4"}, format="json").status_code, 200)
        self.assertEqual(session.get("/").status_code, 302)

    def test_changing_your_own_password_keeps_you_signed_in(self):
        url = f"/api/v1/users/{self.root.id}/password/"
        self.client.post(url, {"password": "another-Long-pass-4"}, format="json")
        self.assertEqual(self.client.get("/api/v1/users/").status_code, 200)

    def test_every_change_is_audited_without_passwords(self):
        self.create()
        self.patch(self.viewer, role=ADMIN, email="v@example.com", is_active=False)
        self.client.post(f"/api/v1/users/{self.viewer.id}/password/", {"password": "another-Long-pass-4"}, format="json")
        self.assertEqual(
            set(UserAudit.objects.values_list("action", flat=True)),
            {"created", "role_changed", "email_changed", "deactivated", "password_reset"},
        )
        self.assertEqual(
            UserAudit.objects.get(action="role_changed").detail, {"old": VIEWER, "new": ADMIN}
        )
        stored = str(list(UserAudit.objects.values()))
        self.assertNotIn(PASSWORD, stored)
        self.assertNotIn("another-Long-pass-4", stored)

    def test_no_op_is_not_audited(self):
        self.patch(self.viewer, role=VIEWER)
        self.assertFalse(UserAudit.objects.exists())


class MappingTests(TestCase):
    def test_existing_staff_keep_their_abilities(self):
        keeper = User.objects.create_user("keeper", is_staff=True)
        keeper.user_permissions.add(Permission.objects.get(codename="delete_logevent"))
        plain = User.objects.create_user("plain", is_staff=True)
        not_staff = User.objects.create_user("notstaff")
        not_staff.user_permissions.add(Permission.objects.get(codename="delete_logevent"))

        import_module("accounts.migrations.0002_map_existing_accounts").map_accounts(apps, None)

        self.assertEqual(get_role(keeper), ADMIN)
        self.assertEqual(get_role(plain), VIEWER)
        self.assertEqual(get_role(not_staff), VIEWER)


class LockoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("person", password=PASSWORD)

    def login(self, password="wrong", username="person", ip="203.0.113.5", url="/login/", **extra):
        return self.client.post(url, {"username": username, "password": password}, REMOTE_ADDR=ip, **extra)

    def fail(self, times=5, **kwargs):
        for _ in range(times):
            response = self.login(**kwargs)
        return response

    def test_locks_after_five_failures_even_with_the_right_password(self):
        self.assertNotContains(self.fail(), "Too many failed attempts")
        response = self.login(PASSWORD)
        self.assertContains(response, "Too many failed attempts")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_username_case_does_not_dodge_the_lock(self):
        self.fail(3)
        self.fail(2, username="PERSON")
        self.assertContains(self.login(PASSWORD), "Too many failed attempts")

    def test_other_addresses_are_not_locked(self):
        self.fail()
        self.assertEqual(self.login(PASSWORD, ip="198.51.100.9").status_code, 302)

    def test_lock_ends_and_is_not_extended_by_trying(self):
        self.fail()
        self.fail(10)
        self.assertEqual(LoginFailure.objects.count(), 5)
        LoginFailure.objects.update(at=timezone.now() - timedelta(minutes=16))
        self.assertEqual(self.login(PASSWORD).status_code, 302)

    def test_success_clears_failures(self):
        self.fail(4)
        self.login(PASSWORD)
        self.assertFalse(LoginFailure.objects.exists())

    def test_one_address_trying_many_usernames_is_locked(self):
        for i in range(30):
            self.login(username=f"guess{i}")
        self.assertContains(self.login(PASSWORD), "Too many failed attempts")

    def test_django_admin_login_is_covered(self):
        root = User.objects.create_superuser("root", password=PASSWORD)
        self.fail(username="root", url="/admin/login/")
        self.assertEqual(self.login(PASSWORD, "root", url="/admin/login/").status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(root.is_active)

    @override_settings(HTTPS_ENABLED=True)
    def test_behind_caddy_the_last_forwarded_address_counts(self):
        for i in range(5):
            self.login(HTTP_X_FORWARDED_FOR=f"10.0.0.{i}, 203.0.113.77")
        self.assertEqual(
            set(LoginFailure.objects.values_list("address", flat=True)), {"203.0.113.77"}
        )

    def test_forwarded_header_is_ignored_without_a_proxy(self):
        for i in range(5):
            self.login(HTTP_X_FORWARDED_FOR=f"10.0.0.{i}")
        self.assertContains(self.login(PASSWORD), "Too many failed attempts")

    def test_ipv6_is_grouped_by_network(self):
        for i in range(5):
            self.login(ip=f"2001:db8::{i}")
        self.assertContains(self.login(PASSWORD, ip="2001:db8::99"), "Too many failed attempts")

    def test_password_reset_unlocks(self):
        self.fail()
        unlock(self.user)
        self.assertEqual(self.login(PASSWORD).status_code, 302)

    def test_typed_usernames_are_not_stored(self):
        self.login(username="oops-my-password")
        self.assertNotIn("oops", str(list(LoginFailure.objects.values())))


class IdleTimeoutTests(TestCase):
    HOUR = 3600
    SUMMARY = "/api/v1/alerts/summary/"

    def setUp(self):
        User.objects.create_user("viewer", password=PASSWORD)
        patcher = patch("accounts.session_timeout.time.time")
        self.clock = patcher.start()
        self.addCleanup(patcher.stop)
        self.at(0)
        self.client.login(username="viewer", password=PASSWORD)
        self.client.get("/")

    def at(self, hours):
        self.clock.return_value = 1_800_000_000 + hours * self.HOUR

    def test_cookie_ends_with_the_browser(self):
        response = self.client.post("/login/", {"username": "viewer", "password": PASSWORD})
        self.assertEqual(response.cookies["sessionid"]["max-age"], "")
        self.assertEqual(response.cookies["sessionid"]["expires"], "")

    def test_idle_page_load_goes_to_login(self):
        self.at(8)
        self.assertRedirects(self.client.get("/resolve/"), "/login/?next=/resolve/")

    def test_page_loads_keep_the_session(self):
        for hours in (7, 14, 21):
            self.at(hours)
            self.assertEqual(self.client.get("/").status_code, 200)

    def test_background_refreshes_do_not_keep_the_session(self):
        for hours in (3, 6, 7.9):
            self.at(hours)
            self.assertEqual(self.client.get(self.SUMMARY).status_code, 200)
        self.at(8)
        response = self.client.get(self.SUMMARY)
        self.assertIn(response.status_code, (401, 403))
        self.assertEqual(response["X-LogShift-Signed-Out"], "1")

    def test_marked_requests_and_changes_keep_the_session(self):
        self.at(7)
        self.client.get(self.SUMMARY, headers={"X-LogShift-Active": "1"})
        self.at(14)
        self.client.post("/api/v1/alerts/999/acknowledge/")
        self.at(21)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_signed_in_permission_errors_are_not_marked_signed_out(self):
        response = self.client.get("/api/v1/alert-rules/")
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("X-LogShift-Signed-Out", response)

    def test_expired_session_cannot_be_revived(self):
        key = self.client.session.session_key
        self.at(8)
        self.client.get(self.SUMMARY, headers={"X-LogShift-Active": "1"})
        self.at(1)
        self.client.cookies["sessionid"] = key
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_can_sign_in_again_after_expiry(self):
        self.at(9)
        self.client.post("/login/", {"username": "viewer", "password": PASSWORD})
        self.assertEqual(self.client.get("/").status_code, 200)

    @override_settings(LOGSHIFT_SESSION_IDLE_HOURS=0)
    def test_zero_turns_the_limit_off(self):
        self.at(100)
        self.assertEqual(self.client.get("/").status_code, 200)
