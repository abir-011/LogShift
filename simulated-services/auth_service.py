import os
import json
import uuid
import random
import time
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from heartbeat import send_heartbeat

LOGSHIFT_URL = os.getenv(
    "LOGSHIFT_URL",
    "http://localhost:8000/api/v1/logs/"
)

LOGSHIFT_API_KEY = os.getenv("LOGSHIFT_INGEST_API_KEY")

if not LOGSHIFT_API_KEY:
    raise RuntimeError(
        "LOGSHIFT_INGEST_API_KEY environment variable is not set."
    )


def generate_log(level, event_type, message, exception=None):
    return {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "service_name": "auth-service",
        "service_version": "1.0.0",
        "environment": "development",
        "level": level,
        "event_type": event_type,
        "operation": "authenticate_user",
        "message": message,
        "message_template": message,
        "cloud": {"provider": "local"},
        "log_source": {"provider": "simulated"},
        "performance": {
            "duration_ms": random.randint(50, 300),
            "status_code": 200 if level == "INFO" else 401,
            "outcome": "success" if level == "INFO" else "failure"
        },
        "correlation": {
            "trace_id": f"tr-{uuid.uuid4().hex[:12]}",
            "request_id": f"req-{uuid.uuid4().hex[:8]}"
        },
        "attributes": {
            "user_id": f"user-{random.randint(1000, 9999)}",
            "authentication_method": "password"
        },
        "exception": exception or {},
        "raw": {}
    }


def send_log(log):
    request = Request(
        LOGSHIFT_URL,
        data=json.dumps(log).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-API-Key": LOGSHIFT_API_KEY
        },
        method="POST"
    )

    try:
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read().decode("utf-8"))
            print(f"[SUCCESS] {result['event_id']} | HTTP {response.status}")

    except HTTPError as error:
        print(f"[HTTP ERROR] {error.code}: {error.read().decode('utf-8')}")

    except URLError as error:
        print(f"[CONNECTION ERROR] {error.reason}")

    except OSError as error:
        print(f"[CONNECTION ERROR] {error}")


def generate_random_event():
    events = [
        (
            "INFO",
            "login_success",
            "User authenticated successfully",
            None
        ),
        (
            "WARNING",
            "login_failure",
            "Invalid password entered",
            None
        ),
        (
            "ERROR",
            "suspicious_activity",
            "Multiple failed authentication attempts detected",
            {
                "type": "AuthenticationFailure",
                "message": "Repeated authentication failures detected"
            }
        ),
        (
            "INFO",
            "session_created",
            "User session created successfully",
            None
        ),
        (
            "WARNING",
            "session_expiry",
            "User session is about to expire",
            None
        )
    ]

    level, event_type, message, exception = random.choice(events)

    return generate_log(level, event_type, message, exception)


def run_auth_service():
    # Generate the initial three events when the service starts.
    initial_events = [
        generate_log("INFO", "login_success",
                     "User authenticated successfully"),
        generate_log("WARNING", "login_failure",
                     "Invalid password entered"),
        generate_log(
            "ERROR",
            "suspicious_activity",
            "Multiple failed authentication attempts detected",
            {
                "type": "AuthenticationFailure",
                "message": "Repeated authentication failures detected"
            }
        )
    ]

    for event in initial_events:
        send_log(event)

    last_heartbeat = 0
    next_log_time = time.monotonic() + random.randint(10, 20)

    try:
        while True:
            now = time.monotonic()

            # Send heartbeat every 30 seconds.
            if now - last_heartbeat >= 30:
                send_heartbeat(
                    service_name="auth-service",
                    environment="development",
                    service_version="1.0.0",
                )
                last_heartbeat = time.monotonic()

            # Generate 1–2 new log events at each interval.
            if now >= next_log_time:
                for _ in range(random.randint(1, 2)):
                    send_log(generate_random_event())

                next_log_time = (
                    time.monotonic() + random.randint(10, 20)
                )

            time.sleep(1)

    except KeyboardInterrupt:
        print("[SERVICE] auth-service stopped.")


if __name__ == "__main__":
    print("Starting auth-service simulation...")
    run_auth_service()
    print("Auth-service simulation completed.")
