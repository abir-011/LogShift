from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient, APITestCase

from .models import UserAudit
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
