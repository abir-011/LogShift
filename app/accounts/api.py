"""JSON API for the Users page. Superadmins only."""

from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .lockout import unlock
from .models import UserAudit
from .roles import ROLE_LABELS, SUPERADMIN, can_manage_users, set_role, stored_role

User = get_user_model()


class CanManageUsers(BasePermission):
    message = "Only a superadmin can manage users."

    def has_permission(self, request, view):
        return can_manage_users(request.user)


class UserAPIView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated, CanManageUsers]
    throttle_scope = "log_query"


class BadRequest(Exception):
    pass


def error(message, status=400):
    return Response({"error": message}, status=status)


def serialize(user):
    role = stored_role(user)
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": role,
        "role_label": ROLE_LABELS[role],
        "is_active": user.is_active,
        "last_login": user.last_login,
        "date_joined": user.date_joined,
    }


def audit(request, target, action, **detail):
    UserAudit.objects.create(
        actor=request.user,
        actor_username=request.user.username,
        target=target,
        target_username=target.username,
        action=action,
        detail=detail,
    )


def read(request, allowed):
    data = request.data
    if not isinstance(data, dict):
        raise BadRequest("Send a JSON object.")
    unknown = set(data) - set(allowed)
    if unknown:
        raise BadRequest(f"These fields can't be set: {', '.join(sorted(unknown))}.")
    for field, expected in allowed.items():
        if field in data and not isinstance(data[field], expected):
            raise BadRequest(f"{field} has the wrong type.")
    if "role" in data and data["role"] not in ROLE_LABELS:
        raise BadRequest("Role must be viewer, admin or superadmin.")
    return data


def check_password(password, user):
    try:
        validate_password(password, user)
    except ValidationError as problem:
        raise BadRequest(" ".join(problem.messages))


def check_fields(user):
    try:
        user.full_clean(exclude=["password"])
    except ValidationError as problem:
        raise BadRequest(" ".join(m for ms in problem.message_dict.values() for m in ms))


class UserListView(UserAPIView):
    def get(self, request):
        users = User.objects.prefetch_related("groups").order_by("username")
        return Response({"users": [serialize(u) for u in users]})

    def post(self, request):
        try:
            data = read(request, {"username": str, "email": str, "role": str, "password": str})
            username = data.get("username", "").strip()
            user = User(username=username, email=data.get("email", "").strip())
            # Usernames that differ only in case are too easy to confuse.
            if username and User.objects.filter(username__iexact=username).exists():
                raise BadRequest("That username is already taken.")
            check_fields(user)
            check_password(data.get("password", ""), user)
        except BadRequest as problem:
            return error(str(problem))

        user.set_password(data["password"])
        role = data.get("role", "viewer")
        try:
            with transaction.atomic():
                user.save()
                set_role(user, role)
                audit(request, user, "created", role=role)
        except IntegrityError:
            return error("That username is already taken.")
        return Response(serialize(user), status=201)


class UserDetailView(UserAPIView):
    @transaction.atomic
    def patch(self, request, user_id):
        try:
            data = read(request, {"email": str, "role": str, "is_active": bool})
        except BadRequest as problem:
            return error(str(problem))

        # Lock superadmins first so two requests can't remove the last two.
        superadmins = set(
            User.objects.select_for_update().filter(is_superuser=True, is_active=True)
            .order_by("id").values_list("id", flat=True)
        )
        # Someone may have been demoted while this request waited.
        if request.user.id not in superadmins:
            return error(CanManageUsers.message, status=403)
        user = get_object_or_404(User.objects.select_for_update(), pk=user_id)

        old_role = stored_role(user)
        new_role = data.get("role", old_role)
        active = data.get("is_active", user.is_active)
        loses_access = user.id in superadmins and (new_role != SUPERADMIN or not active)

        if loses_access and superadmins == {user.id}:
            return error("This is the last active superadmin.", status=409)
        if loses_access and user.id == request.user.id:
            return error("You can't demote or deactivate yourself.", status=409)

        if "email" in data and data["email"].strip() != user.email:
            user.email = data["email"].strip()
            try:
                check_fields(user)
            except BadRequest as problem:
                return error(str(problem))
            user.save(update_fields=["email"])
            audit(request, user, "email_changed")

        if new_role != old_role:
            set_role(user, new_role)
            audit(request, user, "role_changed", old=old_role, new=new_role)

        if active != user.is_active:
            user.is_active = active
            user.save(update_fields=["is_active"])
            audit(request, user, "reactivated" if active else "deactivated")

        return Response(serialize(User.objects.get(pk=user.pk)))


class UserPasswordView(UserAPIView):
    def post(self, request, user_id):
        user = get_object_or_404(User, pk=user_id)
        try:
            data = read(request, {"password": str})
            check_password(data.get("password", ""), user)
        except BadRequest as problem:
            return error(str(problem))

        with transaction.atomic():
            user.set_password(data["password"])
            user.save(update_fields=["password"])
            unlock(user)
            audit(request, user, "password_reset")
        # A new password signs the person out everywhere, except here for
        # someone changing their own.
        if user.pk == request.user.pk:
            update_session_auth_hash(request._request, user)
        return Response({"ok": True})


class UserAuditView(UserAPIView):
    def get(self, request):
        return Response({"entries": [
            {
                "id": entry.id,
                "actor": entry.actor_username,
                "target": entry.target_username,
                "label": entry.get_action_display(),
                "detail": entry.detail,
                "at": entry.at,
            }
            for entry in UserAudit.objects.all()[:50]
        ]})
