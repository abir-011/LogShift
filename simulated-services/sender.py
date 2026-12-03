"""
Delivers events and heartbeats to LogShift. Standard library only.

Events wait in a bounded queue and go out in batches, spaced to stay under
LogShift's limit of 10 batches a minute. Anything temporary (connection lost,
restart, rate limit) is retried with the same event IDs, so a retry can't
store an event twice.
"""

import http.client
import json
import random
import threading
import time
from collections import deque
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

BATCH_INTERVAL_SECONDS = 7
LIVE_BATCH_SIZE = 100
BACKFILL_BATCH_SIZE = 400
MAX_QUEUE = 10_000
MAX_BACKOFF_SECONDS = 60
HEARTBEAT_SECONDS = 30
BATCH_TIMEOUT_SECONDS = 60
HEARTBEAT_TIMEOUT_SECONDS = 8


class FatalError(Exception):
    """Retrying can't help, e.g. the API key is wrong."""


class Retry(Exception):
    """Worth trying again; `events` is what is still undelivered."""

    def __init__(self, reason, after=None, events=None):
        super().__init__(reason)
        self.after = after
        self.events = events


class _NoRedirects(HTTPRedirectHandler):
    # Following one would re-send the API key to wherever it points.
    def redirect_request(self, *args, **kwargs):
        return None


def log(message):
    print(f"{time.strftime('%H:%M:%S')} {message}", flush=True)


def is_local(base_url):
    """
    Only LogShift's own port on this machine. Other local ports may be tunnels
    to production.
    """
    parts = urlsplit(base_url)
    return parts.hostname in ("localhost", "127.0.0.1", "::1") and parts.port == 8000


def _seconds(value):
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


class Client:
    def __init__(self, base_url, api_key):
        self.base_url = base_url
        self.api_key = api_key
        self.opener = build_opener(_NoRedirects)

    def post(self, path, payload, timeout=BATCH_TIMEOUT_SECONDS):
        """Return (status, parsed body or None). Raises Retry or FatalError."""
        request = Request(
            self.base_url + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-API-Key": self.api_key},
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                status, headers, body = response.status, response.headers, response.read()
        except HTTPError as error:
            status, headers = error.code, error.headers
            try:
                with error:
                    body = error.read()
            except (OSError, http.client.HTTPException):
                body = b""
        except (OSError, http.client.HTTPException) as error:  # includes URLError
            raise Retry(f"can't reach LogShift ({getattr(error, 'reason', error)})")

        if status in (401, 403):
            raise FatalError("LogShift rejected the API key (LOGSHIFT_INGEST_API_KEY).")
        if status in (408, 429) or status >= 500:
            raise Retry(f"HTTP {status}", after=_seconds(headers.get("Retry-After")))
        if 300 <= status < 400 or status == 404:
            raise FatalError(f"HTTP {status} from {self.base_url}{path}: check the target address.")

        try:
            return status, json.loads(body)
        except ValueError:
            return status, None


class Sender:
    def __init__(self, client, stop, interval=BATCH_INTERVAL_SECONDS):
        self.client = client
        self.stop = stop
        self.interval = interval
        self.queue = deque()
        self.lock = threading.Lock()
        self.sent = 0
        self.rejected = 0
        self.dropped = 0
        self.failures = 0
        self.fatal = None

    # --- Delivery ---------------------------------------------------------

    def deliver(self, events):
        """Send events. Ones LogShift refuses for good are dropped and counted."""
        pending = [list(events)]

        while pending:
            batch = pending[0]
            if not batch:
                pending.pop(0)
                continue
            try:
                status, body = self.client.post("/api/v1/logs/batch/", {"logs": batch})
            except Retry as error:
                error.events = [event for part in pending for event in part]
                raise

            if status == 201:
                self.sent += len(batch)
                pending.pop(0)
                continue

            # One bad event fails the whole batch: leave it out and try again.
            errors = body.get("errors") if isinstance(body, dict) else None
            if (status == 400 and isinstance(errors, list)
                    and len(errors) == len(batch) and any(errors)):
                for error in filter(None, errors):
                    if "already exists" in json.dumps(error):
                        self.sent += 1  # An earlier try got through.
                    else:
                        self.rejected += 1
                        log(f"REJECTED  {json.dumps(error)[:200]}")
                pending[0] = [e for e, error in zip(batch, errors) if not error]
            # Too big, or a duplicate the server didn't name: narrow it down.
            elif status in (409, 413) and len(batch) > 1:
                half = len(batch) // 2
                pending[0:1] = [batch[:half], batch[half:]]
            elif status == 409:
                self.sent += 1
                pending.pop(0)
            else:
                self.rejected += len(batch)
                log(f"REJECTED  {len(batch)} events: HTTP {status} {str(body)[:200]}")
                pending.pop(0)

    def deliver_with_retry(self, events, deadline=None):
        """True once delivered. If stopped or out of time, requeues the rest."""
        while True:
            try:
                self.deliver(events)
            except Retry as error:
                events = error.events
                self.failures += 1
                wait = min(MAX_BACKOFF_SECONDS, 2 ** min(self.failures, 6))
                wait *= random.uniform(0.75, 1.25)
                if error.after is not None:
                    wait = min(max(error.after, 1), 120)
                log(f"RETRY     {error}; {len(events) + len(self.queue)} waiting, "
                    f"next try in {wait:.0f} s")
                if deadline is None:
                    stopped = self.stop.wait(wait)
                else:
                    stopped = time.monotonic() + wait > deadline
                    if not stopped:
                        time.sleep(wait)
                if stopped:
                    with self.lock:
                        self.queue.extendleft(reversed(events))
                    return False
            else:
                if self.failures:
                    log("RECOVERED LogShift is accepting events again.")
                self.failures = 0
                return True

    # --- Live queue -------------------------------------------------------

    def add(self, events):
        with self.lock:
            self.queue.extend(events)
            while len(self.queue) > MAX_QUEUE:
                self.queue.popleft()
                self.dropped += 1
                if self.dropped % 1000 == 1:
                    log(f"QUEUE FULL dropping the oldest events ({self.dropped} so far)")

    def _take(self, size):
        with self.lock:
            return [self.queue.popleft() for _ in range(min(size, len(self.queue)))]

    def run(self):
        try:
            while not self.stop.wait(self.interval):
                # A backlog goes out in bigger batches, to catch up.
                size = BACKFILL_BATCH_SIZE if len(self.queue) > LIVE_BATCH_SIZE else LIVE_BATCH_SIZE
                batch = self._take(size)
                if batch:
                    self.deliver_with_retry(batch)
        except FatalError as error:
            self.fatal = error
            self.stop.set()

    def flush(self, seconds=70):
        """After stopping: send what is queued. Returns how many are left."""
        deadline = time.monotonic() + seconds
        try:
            while self.queue and time.monotonic() < deadline:
                if not self.deliver_with_retry(self._take(BACKFILL_BATCH_SIZE), deadline):
                    break
        except FatalError as error:
            self.fatal = error
        return len(self.queue)


class Heartbeats:
    """Sent from their own thread, so slow log delivery can't delay them."""

    def __init__(self, client, stop, services, environment, version, is_down):
        self.client = client
        self.stop = stop
        self.services = services
        self.environment = environment
        self.version = version  # service -> version
        self.is_down = is_down  # service -> bool
        self.fatal = None

    def beat(self, service):
        try:
            status, body = self.client.post("/api/v1/services/heartbeat/", {
                "service_name": service,
                "environment": self.environment,
                "service_version": self.version(service),
            }, timeout=HEARTBEAT_TIMEOUT_SECONDS)
            if status >= 400:
                log(f"HEARTBEAT {service}: HTTP {status} {str(body)[:200]}")
        except Retry as error:
            log(f"HEARTBEAT {service}: {error}")

    def run(self):
        try:
            while True:
                for service in self.services:
                    if not self.is_down(service):
                        self.beat(service)
                if self.stop.wait(HEARTBEAT_SECONDS):
                    return
        except FatalError as error:
            self.fatal = error
            self.stop.set()
