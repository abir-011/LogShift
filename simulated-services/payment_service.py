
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


def generate_log(level, event_type, message, performance, exception=None):
    return {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "service_name": "payment-service",
        "service_version": "1.0.0",
        "environment": "development",
        "level": level,
        "event_type": event_type,
        "operation": "process_payment",
        "message": message,
        "message_template": message,
        "cloud": {
            "provider": "local"
        },
        "log_source": {
            "provider": "simulated"
        },
        "performance": performance,
        "correlation": {
            "trace_id": f"tr-{uuid.uuid4().hex[:12]}",
            "request_id": f"req-{uuid.uuid4().hex[:8]}"
        },
        "attributes": {
            "payment_id": f"pay-{random.randint(1000, 9999)}",
            "gateway": "stripe"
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
            "payment_success",
            "Payment processed successfully",
            {
                "duration_ms": random.randint(100, 500),
                "status_code": 200,
                "outcome": "success"
            },
            None
        ),
        (
            "ERROR",
            "dependency_failure",
            "Payment gateway timeout",
            {
                "duration_ms": random.randint(5000, 6000),
                "status_code": 504,
                "outcome": "failure"
            },
            {
                "type": "GatewayTimeout",
                "message": "Payment provider did not respond within 5 seconds"
            }
        ),
        (
            "WARNING",
            "slow_operation",
            "Payment processing is slower than expected",
            {
                "duration_ms": random.randint(2000, 4000),
                "status_code": 200,
                "outcome": "success"
            },
            None
        ),
        (
            "WARNING",
            "payment_retry",
            "Payment request required a retry",
            {
                "duration_ms": random.randint(1000, 3000),
                "status_code": 200,
                "outcome": "success"
            },
            None
        ),
        (
            "ERROR",
            "payment_declined",
            "Payment was declined by the payment provider",
            {
                "duration_ms": random.randint(200, 1000),
                "status_code": 402,
                "outcome": "failure"
            },
            {
                "type": "PaymentDeclined",
                "message": "Payment provider declined the transaction"
            }
        )
    ]

    level, event_type, message, performance, exception = random.choice(events)

    return generate_log(
        level,
        event_type,
        message,
        performance,
        exception
    )


def run_payment_service():
    # Generate the initial three events when the service starts.
    initial_events = [
        generate_log(
            "INFO",
            "payment_success",
            "Payment processed successfully",
            {
                "duration_ms": random.randint(100, 500),
                "status_code": 200,
                "outcome": "success"
            }
        ),
        generate_log(
            "ERROR",
            "dependency_failure",
            "Payment gateway timeout",
            {
                "duration_ms": 5032,
                "status_code": 504,
                "outcome": "failure"
            },
            {
                "type": "GatewayTimeout",
                "message": "Payment provider did not respond within 5 seconds"
            }
        ),
        generate_log(
            "WARNING",
            "slow_operation",
            "Payment processing is slower than expected",
            {
                "duration_ms": random.randint(2000, 4000),
                "status_code": 200,
                "outcome": "success"
            }
        )
    ]

    for event in initial_events:
        send_log(event)

    last_heartbeat = 0
    next_log_time = time.monotonic() + random.randint(20, 30)

    try:
        while True:
            now = time.monotonic()

            # Send heartbeat every 30 seconds.
            if now - last_heartbeat >= 30:
                send_heartbeat(
                    service_name="payment-service",
                    environment="development",
                    service_version="1.0.0",
                )
                last_heartbeat = time.monotonic()

            # Generate 1–2 new log events at each interval.
            if now >= next_log_time:
                for _ in range(random.randint(1, 2)):
                    send_log(generate_random_event())

                next_log_time = (
                    time.monotonic() + random.randint(20, 30)
                )

            time.sleep(1)

    except KeyboardInterrupt:
        print("[SERVICE] payment-service stopped.")


if __name__ == "__main__":
    print("Starting payment-service simulation...")
    run_payment_service()
    print("Payment-service simulation completed.")
