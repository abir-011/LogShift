"""Incidents to play on demand: what breaks, and how it ramps up and down."""

from traffic import ORDER, PAYMENT, Conditions

DESCRIPTIONS = {
    "payment-outage": "the payment gateway times out; orders fail with it",
    "slow-db": "the database slows down; latency climbs, some queries time out",
    "bad-deploy": "order-service 2.4.0 ships a bug, then is rolled back",
    "service-down": "payment-service stops: no logs, no heartbeat; orders fail",
    "traffic-spike": "six times the traffic, a little slower",
}


def ramp(progress):
    """0 -> 1 over the first 15 %, back to 0 over the last 15 %."""
    return max(0.0, min(1.0, progress / 0.15, (1 - progress) / 0.15))


def conditions_for(name, progress):
    """Conditions part-way (0..1) through a scenario; normal outside it."""
    if name is None or not 0 <= progress < 1:
        return Conditions()
    level = ramp(progress)

    if name == "payment-outage":
        return Conditions(gateway_failure=0.02 + 0.86 * level)
    if name == "slow-db":
        return Conditions(db_latency=1 + 11 * level, db_timeout=0.4 * level)
    if name == "bad-deploy":
        # A release is live or it isn't, so there is no ramp.
        return Conditions(deploy_bug=0.5, versions={ORDER: "2.4.0"})
    if name == "service-down":
        return Conditions(down=frozenset([PAYMENT]))
    if name == "traffic-spike":
        return Conditions(rate=1 + 5 * level, db_latency=1 + 0.8 * level,
                          gateway_latency=1 + 0.5 * level)
    raise ValueError(f"Unknown scenario: {name}")
