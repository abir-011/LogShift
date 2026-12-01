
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
        "service_name": "order-service",
        "service_version": "1.0.0",
        "environment": "development",
        "level": level,
        "event_type": event_type,
        "operation": "process_order",
        "message": message,
        "message_template": message,
        "cloud": {"provider": "local"},
        "log_source": {"provider": "simulated"},
        "performance": {
            "duration_ms": random.randint(100, 5000),
            "status_code": 500 if level == "ERROR" else 200,
            "outcome": "failure" if level == "ERROR" else "success"
        },
        "correlation": {
            "trace_id": f"tr-{uuid.uuid4().hex[:12]}",
            "request_id": f"req-{uuid.uuid4().hex[:8]}"
        },
        "attributes": {
            "order_id": f"ord-{random.randint(10000, 99999)}",
            "customer_id": f"cust-{random.randint(1000, 9999)}"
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
            "order_created",
            "New order created successfully",
            None
        ),
        (
            "WARNING",
            "processing_delay",
            "Order processing is taking longer than expected",
            None
        ),
        (
            "ERROR",
            "order_processing_failure",
            "Failed to process customer order",
            {
                "type": "OrderProcessingError",
                "message": "Inventory service unavailable"
            }
        ),
        (
            "INFO",
            "order_completed",
            "Customer order completed successfully",
            None
        ),
        (
            "WARNING",
            "inventory_low",
            "Product inventory is running low",
            None
        ),
        (
            "ERROR",
            "shipping_failure",
            "Unable to schedule order shipment",
            {
                "type": "ShippingError",
                "message": "Shipping provider unavailable"
            }
        )
    ]

    level, event_type, message, exception = random.choice(events)

    return generate_log(level, event_type, message, exception)


def run_order_service():
    # Generate the initial three events when the service starts.
    initial_events = [
        generate_log(
            "INFO",
            "order_created",
            "New order created successfully"
        ),
        generate_log(
            "WARNING",
            "processing_delay",
            "Order processing is taking longer than expected"
        ),
        generate_log(
            "ERROR",
            "order_processing_failure",
            "Failed to process customer order",
            {
                "type": "OrderProcessingError",
                "message": "Inventory service unavailable"
            }
        )
    ]

    for event in initial_events:
        send_log(event)

    last_heartbeat = 0
    next_log_time = time.monotonic() + random.randint(15, 25)

    try:
        while True:
            now = time.monotonic()

            # Send heartbeat every 30 seconds.
            if now - last_heartbeat >= 30:
                send_heartbeat(
                    service_name="order-service",
                    environment="development",
                    service_version="1.0.0",
                )
                last_heartbeat = time.monotonic()

            # Generate 1–2 new log events at each interval.
            if now >= next_log_time:
                for _ in range(random.randint(1, 2)):
                    send_log(generate_random_event())

                next_log_time = (
                    time.monotonic() + random.randint(15, 25)
                )

            time.sleep(1)

    except KeyboardInterrupt:
        print("[SERVICE] order-service stopped.")


if __name__ == "__main__":
    print("Starting order-service simulation...")
    run_order_service()
    print("Order-service simulation completed.")
