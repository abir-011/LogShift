"""
Signs people out after a period without activity.

Pages refresh themselves in the background, so a request alone is not
activity. What counts: loading a page, changing something, or a request that
session.js marked as following a click, key press or scroll.
"""

import time

from django.conf import settings
from django.contrib.auth import logout

SESSION_KEY = "last_activity"
ACTIVE_HEADER = "X-LogShift-Active"
SIGNED_OUT_HEADER = "X-LogShift-Signed-Out"

# Don't write the session on every request of a busy page.
SAVE_EVERY_SECONDS = 60


def is_activity(request):
    return (
        not request.path.startswith("/api/")
        or request.method not in ("GET", "HEAD", "OPTIONS")
        or request.headers.get(ACTIVE_HEADER) == "1"
    )


class IdleTimeoutMiddleware:
    """Must come after AuthenticationMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        idle_limit = settings.LOGSHIFT_SESSION_IDLE_HOURS * 3600

        if idle_limit > 0 and request.user.is_authenticated:
            now = int(time.time())
            last = request.session.get(SESSION_KEY)

            if last is not None and now - last >= idle_limit:
                logout(request)
            elif last is None or (
                now - last >= min(SAVE_EVERY_SECONDS, idle_limit / 10) and is_activity(request)
            ):
                request.session[SESSION_KEY] = now

        response = self.get_response(request)

        # Tells an open page to go to the login page (see session.js).
        if response.status_code in (401, 403) and not request.user.is_authenticated:
            response[SIGNED_OUT_HEADER] = "1"

        return response
