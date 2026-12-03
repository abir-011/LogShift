"""
Slows down password guessing on every sign-in form.

After 5 failures for a username from one address, or 30 from one address for
any usernames, sign-in from that address pauses until the failures are 15
minutes old. Locking per address means a stranger can't lock someone out of
their own account by guessing from elsewhere.

Failures live in the database because Gunicorn runs several workers.
"""

import ipaddress
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.exceptions import PermissionDenied
from django.dispatch import receiver
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import LoginFailure

WINDOW = timedelta(minutes=15)
MAX_PER_USER = 5
MAX_PER_ADDRESS = 30


def user_key(username):
    # Hashed: people sometimes type a password into the username box.
    return salted_hmac(
        "accounts.lockout", str(username or "").casefold(), algorithm="sha256"
    ).hexdigest()


def client_address(request):
    meta = getattr(request, "META", {})
    value = meta.get("REMOTE_ADDR", "")
    if settings.HTTPS_ENABLED:
        # Only Caddy can reach Django then, and it sets this header. The last
        # entry is the one Caddy added; earlier ones could be made up.
        value = meta.get("HTTP_X_FORWARDED_FOR", value).split(",")[-1].strip()
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return "unknown"
    if address.version == 6:
        # One IPv6 customer controls at least a /64.
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


def is_locked(request, username):
    recent = LoginFailure.objects.filter(
        address=client_address(request), at__gt=timezone.now() - WINDOW
    )
    return (
        recent.filter(user_key=user_key(username)).count() >= MAX_PER_USER
        or recent.count() >= MAX_PER_ADDRESS
    )


class LockoutBackend:
    """First in AUTHENTICATION_BACKENDS: refuses before a password is checked."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if request is not None and is_locked(request, username):
            request.login_locked = True
            raise PermissionDenied
        return None


@receiver(user_login_failed, dispatch_uid="lockout-failed")
def record_failure(sender, credentials, request=None, **kwargs):
    # Attempts during a lock aren't counted, so a lock always ends.
    if request is None or getattr(request, "login_locked", False):
        return
    now = timezone.now()
    LoginFailure.objects.filter(at__lt=now - timedelta(days=1)).delete()
    LoginFailure.objects.create(
        user_key=user_key(credentials.get("username")),
        address=client_address(request),
        at=now,
    )


@receiver(user_logged_in, dispatch_uid="lockout-clear")
def clear_failures(sender, request, user, **kwargs):
    if request is not None:
        LoginFailure.objects.filter(
            user_key=user_key(user.get_username()), address=client_address(request)
        ).delete()


def unlock(user):
    LoginFailure.objects.filter(user_key=user_key(user.get_username())).delete()
