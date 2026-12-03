"""
Makes realistic events for three services that call each other:

    order-service -> auth-service (check the caller), payment-service

A journey (sign-in, browsing orders, checkout) is one trace: its events share
a trace ID, and each points at its parent span.
"""

import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

AUTH, ORDER, PAYMENT = "auth-service", "order-service", "payment-service"
SERVICES = (AUTH, ORDER, PAYMENT)
BASE_VERSIONS = {AUTH: "1.4.2", ORDER: "2.3.0", PAYMENT: "1.9.1"}


@dataclass
class Conditions:
    """How things are right now; scenarios change these."""

    rate: float = 1.0
    gateway_failure: float = 0.02
    order_failure: float = 0.012
    auth_failure: float = 0.01
    db_latency: float = 1.0
    gateway_latency: float = 1.0
    db_timeout: float = 0.0
    deploy_bug: float = 0.0
    down: frozenset = frozenset()
    versions: dict = field(default_factory=dict)

    def version(self, service):
        return self.versions.get(service, BASE_VERSIONS[service])


@dataclass
class _Journey:
    conditions: Conditions
    trace_id: str
    request_id: str
    user: str
    elapsed: int = 0
    events: list = field(default_factory=list)

    def spend(self, ms):
        self.elapsed += ms
        return ms


def utc_now():
    return datetime.now(timezone.utc)


def daily_rate(when):
    """1 at 3 pm local time, 0.5 at 3 am."""
    local = when.astimezone()
    hour = local.hour + local.minute / 60
    return 0.75 + 0.25 * math.cos((hour - 15) / 24 * 2 * math.pi)


class Traffic:
    def __init__(self, environment="development", rng=None):
        self.environment = environment
        self.rng = rng or random.Random()

    # --- Building blocks --------------------------------------------------

    def _ms(self, median, spread=0.35, factor=1.0):
        """Latency: mostly near the median, with a long tail."""
        return max(1, round(self.rng.lognormvariate(math.log(median * factor), spread)))

    def _chance(self, probability):
        return self.rng.random() < probability

    def _id(self, prefix, length):
        return f"{prefix}-{self.rng.getrandbits(length * 4):0{length}x}"

    def _event(self, j, service, level, event_type, operation, template, values,
               duration_ms, status_code, parent=None, exception=None):
        span = self._id("sp", 8)
        correlation = {
            "trace_id": j.trace_id,
            "request_id": j.request_id,
            "span_id": span,
        }
        if parent:
            correlation["parent_span_id"] = parent

        j.events.append({
            # Not from rng: must be unique even when --seed repeats a run.
            "event_id": f"evt-{uuid.uuid4().hex}",
            "elapsed_ms": j.elapsed,
            "service_name": service,
            "service_version": j.conditions.version(service),
            "environment": self.environment,
            "level": level,
            "event_type": event_type,
            "operation": operation,
            "message": template.format(**values),
            "message_template": template,
            "cloud": {"provider": "local"},
            "log_source": {"provider": "simulated"},
            "performance": {
                "duration_ms": duration_ms,
                "status_code": status_code,
                "outcome": "failure" if status_code >= 400 else "success",
            },
            "correlation": correlation,
            "attributes": {"user_id": j.user, **values},
            "exception": exception or {},
            "raw": {},
        })
        return span

    # --- Journeys ---------------------------------------------------------

    def journey(self, ended_at, conditions):
        """One user's journey as a list of events, finishing at ended_at."""
        j = _Journey(
            conditions=conditions,
            trace_id=self._id("tr", 16),
            request_id=self._id("req", 8),
            user=f"user-{self.rng.randint(1000, 1999)}",
        )
        kind = self.rng.choices(
            [self._sign_in, self._browse, self._checkout], [25, 25, 50]
        )[0]
        kind(j)

        events = []
        for event in j.events:
            before_end = timedelta(milliseconds=j.elapsed - event.pop("elapsed_ms"))
            # A service that is down logs nothing.
            if event["service_name"] not in conditions.down:
                event["timestamp"] = (
                    (ended_at - before_end).astimezone(timezone.utc).isoformat()
                )
                events.append(event)
        return events

    def _sign_in(self, j):
        c = j.conditions
        user = {"user_id": j.user}
        duration = j.spend(self._ms(110, factor=c.db_latency))

        if self._chance(c.auth_failure):
            self._event(j, AUTH, "ERROR", "identity_store_error", "authenticate_user",
                        "Identity store did not respond for {user_id}", user, duration, 503,
                        exception={"type": "IdentityStoreError",
                                   "message": "connection reset by peer"})
        elif self._chance(0.07):
            attempts = self.rng.choices([1, 2, 3, 5], [70, 18, 9, 3])[0]
            values = {**user, "attempts": attempts}
            if attempts >= 5:
                self._event(j, AUTH, "WARNING", "account_locked", "authenticate_user",
                            "Account {user_id} locked after {attempts} failed sign-ins",
                            values, duration, 423)
            else:
                self._event(j, AUTH, "WARNING", "login_failure", "authenticate_user",
                            "Invalid password for {user_id} (attempt {attempts})",
                            values, duration, 401)
        else:
            self._event(j, AUTH, "INFO", "login_success", "authenticate_user",
                        "User {user_id} signed in", user, duration, 200)

    def _authorise(self, j):
        """Check the caller's token. Returns the span, or None if refused."""
        user = {"user_id": j.user}
        duration = j.spend(self._ms(18, factor=j.conditions.db_latency))

        if self._chance(0.015):
            self._event(j, AUTH, "INFO", "token_expired", "validate_token",
                        "Token for {user_id} expired, sign-in needed", user, duration, 401)
            return None
        return self._event(j, AUTH, "DEBUG" if self._chance(0.3) else "INFO",
                           "token_validated", "validate_token",
                           "Token validated for {user_id}", user, duration, 200)

    def _order_fails(self, j, operation, parent, values):
        """Log a database timeout or a bug in a bad release; True if one hit."""
        c = j.conditions
        if self._chance(c.db_timeout):
            duration = j.spend(self._ms(5000, 0.03))
            self._event(j, ORDER, "ERROR", "database_timeout", operation,
                        "Database query timed out after {timeout_ms} ms",
                        {**values, "timeout_ms": 5000}, duration, 503, parent,
                        {"type": "QueryTimeout",
                         "message": "canceling statement due to statement timeout"})
            return True
        if self._chance(c.deploy_bug):
            duration = j.spend(self._ms(25))
            self._event(j, ORDER, "CRITICAL" if self._chance(0.1) else "ERROR",
                        "unhandled_exception", operation,
                        "Unhandled exception in {handler}",
                        {**values, "handler": operation}, duration, 500, parent,
                        {"type": "TypeError",
                         "message": "'NoneType' object is not subscriptable",
                         "stack_trace": (f"orders/handlers.py:142 in {operation}\n"
                                         "orders/pricing.py:58 in apply_discount")})
            return True
        return False

    def _browse(self, j):
        parent = self._authorise(j)
        if parent is None or self._order_fails(j, "list_orders", parent, {}):
            return
        duration = j.spend(self._ms(70, factor=j.conditions.db_latency))
        slow = duration > 1000
        self._event(j, ORDER, "WARNING" if slow else "INFO",
                    "slow_operation" if slow else "orders_listed", "list_orders",
                    "Listed {count} orders in {duration_ms} ms",
                    {"count": self.rng.randint(0, 25), "duration_ms": duration},
                    duration, 200, parent)

    def _checkout(self, j):
        c = j.conditions
        parent = self._authorise(j)
        if parent is None:
            return
        order = {"order_id": f"ord-{self.rng.randint(100000, 999999)}"}

        if self._order_fails(j, "create_order", parent, order):
            return
        duration = j.spend(self._ms(120, factor=c.db_latency))
        if self._chance(c.order_failure):
            self._event(j, ORDER, "ERROR", "order_processing_failure", "create_order",
                        "Could not reserve stock for {order_id}", order, duration, 500, parent,
                        {"type": "InventoryError", "message": "inventory service unavailable"})
            return

        slow = duration > 1500
        created = self._event(j, ORDER, "WARNING" if slow else "INFO",
                              "processing_delay" if slow else "order_created", "create_order",
                              "Order {order_id} created ({items} items)",
                              {**order, "items": self.rng.randint(1, 6)},
                              duration, 201, parent)
        paid = self._pay(j, created, order)
        if paid is None:
            return

        duration = j.spend(self._ms(60, factor=c.db_latency))
        if self._chance(0.02):
            self._event(j, ORDER, "WARNING", "inventory_low", "complete_order",
                        "Stock low for {sku}: {remaining} left",
                        {**order, "sku": f"sku-{self.rng.randint(100, 180)}",
                         "remaining": self.rng.randint(1, 5)}, duration, 200, paid)
        self._event(j, ORDER, "INFO", "order_completed", "complete_order",
                    "Order {order_id} completed", order, duration, 200, paid)

    def _pay(self, j, parent, order):
        """Returns the payment's span, or None if the order wasn't paid for."""
        c = j.conditions
        payment = {
            **order,
            "payment_id": self._id("pay", 8),
            "amount": round(self.rng.lognormvariate(math.log(45), 0.7), 2),
            "gateway": "stripe",
        }

        if PAYMENT in c.down:
            duration = j.spend(self._ms(2000, 0.05))
            self._event(j, ORDER, "ERROR", "dependency_failure", "request_payment",
                        "Payment for {order_id} failed: could not reach payment-service",
                        order, duration, 503, parent,
                        {"type": "ConnectionRefused",
                         "message": f"{PAYMENT} refused the connection"})
            return None

        attempts = 0
        while attempts < 2 and self._chance(c.gateway_failure if attempts == 0
                                            else max(c.gateway_failure, 0.5)):
            attempts += 1
            duration = j.spend(self._ms(5050, 0.02))
            if attempts == 1:
                self._event(j, PAYMENT, "WARNING", "payment_retry", "process_payment",
                            "Gateway timed out for {payment_id}, retrying",
                            payment, duration, 504, parent)

        if attempts == 2:
            self._event(j, PAYMENT, "ERROR", "dependency_failure", "process_payment",
                        "Gateway timed out for {payment_id} after {attempts} attempts",
                        {**payment, "attempts": attempts}, duration, 504, parent,
                        {"type": "GatewayTimeout",
                         "message": "no response from the payment provider within 5 seconds"})
            self._event(j, ORDER, "ERROR", "order_processing_failure", "request_payment",
                        "Order {order_id} not completed: payment failed",
                        order, duration, 502, parent,
                        {"type": "PaymentFailed", "message": f"{PAYMENT} returned 504"})
            return None

        duration = j.spend(self._ms(260, factor=c.gateway_latency))
        if self._chance(0.03):
            # The customer's bank said no: normal business, not an error.
            reason = self.rng.choice(["insufficient funds", "card expired", "do not honour"])
            self._event(j, PAYMENT, "WARNING", "payment_declined", "process_payment",
                        "Payment {payment_id} declined: {reason}",
                        {**payment, "reason": reason}, duration, 402, parent)
            return None
        slow = duration > 2000
        return self._event(j, PAYMENT, "WARNING" if slow else "INFO",
                           "slow_operation" if slow else "payment_success", "process_payment",
                           "Payment {payment_id} of {amount} captured",
                           payment, duration, 200, parent)
