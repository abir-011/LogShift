"""
Simulated services for LogShift. Standard library only.

    python simulated-services/simulate.py                             normal traffic
    python simulated-services/simulate.py --scenario payment-outage   an incident
    python simulated-services/simulate.py --backfill 7d               fill in history

Set LOGSHIFT_INGEST_API_KEY, or leave it unset for localhost:8000 to use the
key in the project's .env. LOGSHIFT_URL or --url picks the target.
"""

import argparse
import json
import os
import random
import re
import sys
import threading
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from scenarios import DESCRIPTIONS, conditions_for
from sender import (
    BACKFILL_BATCH_SIZE, BATCH_INTERVAL_SECONDS, Client, FatalError, Heartbeats,
    Sender, is_local, log,
)
from traffic import SERVICES, Traffic, daily_rate, utc_now

DEFAULT_URL = "http://localhost:8000"
LOCAL_NAMES = ("localhost", "127.0.0.1", "::1")
MAX_BACKFILL = timedelta(days=30)
BACKFILL_CALM = timedelta(hours=1)
EVENTS_PER_JOURNEY = 2.7
INCIDENT_DENSITY = 6
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


# --- Options ---------------------------------------------------------------

def parse_duration(text):
    match = re.fullmatch(r"(\d{1,6}(?:\.\d+)?)([smhd])", text.strip().lower())
    if not match or float(match[1]) <= 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a duration like 30s, 10m, 2h or 7d")
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[match[2]]
    return timedelta(**{unit: float(match[1])})


def parse_rate(text):
    try:
        value = float(text)
    except ValueError:
        value = 0
    if not 0 < value <= 200:
        raise argparse.ArgumentTypeError("must be above 0 and at most 200")
    return value


def base_url(text):
    """Accepts a bare address or the old .../api/v1/logs/ form."""
    parts = urlsplit(text.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SystemExit(f"Not a web address: {text}")
    if parts.username or parts.password:
        raise SystemExit("Don't put credentials in the address.")
    if parts.scheme == "http" and parts.hostname not in LOCAL_NAMES:
        raise SystemExit("Use https:// for anything but this machine: "
                         "the API key is sent with every request.")
    return f"{parts.scheme}://{parts.netloc}"


def key_from_env_file():
    path = Path(__file__).resolve().parent.parent / ".env"
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "LOGSHIFT_INGEST_API_KEY":
                return value.strip().strip("\"'")
    except OSError:
        pass
    return ""


def confirm_target(url, what, assume_yes):
    print(f"Target:  {url}\nSending: {what}", flush=True)
    if is_local(url):
        return
    print("This is not your local LogShift on port 8000, so it may be PRODUCTION\n"
          "(another local port can be a tunnel). Simulated logs are stored next to\n"
          "real ones.", flush=True)
    if assume_yes:
        return
    if not (sys.stdin and sys.stdin.isatty()):
        raise SystemExit("Stopped: add --yes to send there without being asked.")
    try:
        answer = input("Type yes to continue: ")
    except EOFError:
        answer = ""
    if answer.strip().lower() != "yes":
        raise SystemExit("Stopped. Nothing was sent.")


def build_parser():
    parser = argparse.ArgumentParser(
        description="Send realistic simulated logs to LogShift.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="scenarios:\n" + "\n".join(
            f"  {name:16}{text}" for name, text in DESCRIPTIONS.items()),
    )
    add = parser.add_argument
    add("--scenario", choices=list(DESCRIPTIONS), help="incident to play once")
    add("--after", type=parse_duration, default=timedelta(minutes=2),
        help="normal traffic before the incident (default 2m)")
    add("--duration", type=parse_duration, default=timedelta(minutes=10),
        help="how long the incident lasts (default 10m)")
    add("--stop-after", type=parse_duration,
        help="stop after this long (default: run until Ctrl+C)")
    add("--rate", type=parse_rate, default=8.0,
        help="user journeys a minute at the busiest hour, about 3 logs each (default 8)")
    add("--backfill", type=parse_duration, metavar="PERIOD",
        help="send history for the last PERIOD (at most 30d), then stop")
    add("--events", type=int, default=4000, help="backfill: about how many logs (default 4000)")
    add("--environment", default="development")
    add("--url", default=os.environ.get("LOGSHIFT_URL") or DEFAULT_URL)
    add("--yes", action="store_true", help="don't ask before sending to another target")
    add("--dry-run", action="store_true", help="show a sample; send nothing")
    add("--seed", type=int, help="repeat the same random choices")
    return parser


# --- Backfill --------------------------------------------------------------

def backfill_events(traffic, period, count, now):
    """
    About `count` events over the period, oldest first, following the daily
    pattern, with about one past incident per two days. The last hour is
    calm, so history doesn't raise an alert.
    """
    rng = traffic.rng
    names = ["payment-outage", "slow-db", "bad-deploy", "traffic-spike"]
    incidents = []
    if period >= timedelta(hours=6):
        for index in range(max(1, period // timedelta(days=2))):
            length = timedelta(minutes=rng.randint(30, 60))
            room = period - BACKFILL_CALM - length
            incidents.append((now - period + room * rng.random(), length, names[index % len(names)]))

    def conditions_at(when):
        for start, length, name in incidents:
            if start <= when < start + length:
                return conditions_for(name, (when - start) / length), True
        return conditions_for(None, 0), False

    events = []
    while len(events) < count:
        when = now - period * rng.random()
        # Busier hours keep more of the moments picked.
        if rng.random() > daily_rate(when):
            continue
        conditions, in_incident = conditions_at(when)
        # History is sparse: make incidents denser, or they'd be a log or two.
        copies = round(conditions.rate) * (INCIDENT_DENSITY if in_incident else 1)
        for _ in range(copies):
            events.extend(traffic.journey(when, conditions))

    events.sort(key=lambda event: event["timestamp"])
    return events, sorted(incidents)


def run_backfill(sender, events):
    for start in range(0, len(events), BACKFILL_BATCH_SIZE):
        if start and sender.stop.wait(sender.interval):
            return
        batch = events[start:start + BACKFILL_BATCH_SIZE]
        if not sender.deliver_with_retry(batch):
            return
        log(f"BACKFILL  {start + len(batch)} of {len(events)}")


# --- Live ------------------------------------------------------------------

class Timeline:
    """How far through the scenario this run is."""

    def __init__(self, scenario, after, duration, clock=time.monotonic):
        self.scenario = scenario
        self.after = after.total_seconds()
        self.duration = duration.total_seconds()
        self.clock = clock
        self.started = clock()

    def progress(self):
        return (self.clock() - self.started - self.after) / self.duration

    def conditions(self):
        return conditions_for(self.scenario, self.progress())

    def in_incident(self):
        return self.scenario is not None and 0 <= self.progress() < 1


def run_live(args, client, traffic):
    stop = threading.Event()
    sender = Sender(client, stop)
    timeline = Timeline(args.scenario, args.after, args.duration)
    heartbeats = Heartbeats(
        client, stop, SERVICES, args.environment,
        version=lambda service: timeline.conditions().version(service),
        is_down=lambda service: service in timeline.conditions().down,
    )
    threads = [threading.Thread(target=part.run, daemon=True) for part in (sender, heartbeats)]
    for thread in threads:
        thread.start()

    if args.scenario:
        log(f"SCENARIO  {args.scenario} starts in {args.after} and lasts {args.duration}")

    started = time.monotonic()
    deadline = started + args.stop_after.total_seconds() if args.stop_after else float("inf")
    next_journey = started
    next_report = started + 30
    in_incident = False
    levels = Counter()

    try:
        while time.monotonic() < deadline and not stop.wait(0.2):
            now = time.monotonic()

            if timeline.in_incident() != in_incident:
                in_incident = not in_incident
                log(f"SCENARIO  {args.scenario} "
                    + ("STARTED" if in_incident else "ENDED, back to normal"))

            conditions = timeline.conditions()
            # A scenario should look the same at 3 am as at 3 pm.
            busy = 1.0 if args.scenario else daily_rate(utc_now())
            rate = args.rate * busy * conditions.rate / 60

            # After the laptop sleeps, carry on from now; don't catch up.
            if now - next_journey > 10:
                next_journey = now
            # A wait picked before a spike must not delay the spike.
            next_journey = min(next_journey, now + 5 / rate)

            while next_journey <= now:
                events = traffic.journey(utc_now(), conditions)
                levels.update(event["level"] for event in events)
                sender.add(events)
                next_journey += traffic.rng.expovariate(rate)

            if now >= next_report:
                next_report = now + 30
                log(f"SENT      {sender.sent} ({len(sender.queue)} waiting)  "
                    + " ".join(f"{level}={levels[level]}" for level in LEVELS if levels[level]))
    except KeyboardInterrupt:
        pass

    stop.set()
    log("STOPPING  sending what is left (Ctrl+C again to skip)")
    left = None
    try:
        for thread in threads:
            thread.join()
        if not (sender.fatal or heartbeats.fatal):
            left = sender.flush()
    except KeyboardInterrupt:
        pass
    left = len(sender.queue) if left is None else left

    log(f"DONE      {sender.sent} sent, {sender.rejected} rejected, "
        f"{sender.dropped + left} not sent")
    fatal = sender.fatal or heartbeats.fatal
    if fatal:
        raise SystemExit(f"ERROR: {fatal}")


# --- Main ------------------------------------------------------------------

def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    args.environment = args.environment.strip()
    if args.backfill and args.scenario:
        parser.error("--backfill and --scenario can't be used together")
    if args.backfill and args.backfill > MAX_BACKFILL:
        parser.error("--backfill can be at most 30d")
    if not 1 <= args.events <= 100_000:
        parser.error("--events must be from 1 to 100000")
    if not 1 <= len(args.environment) <= 50:
        parser.error("--environment must be 1 to 50 characters")

    url = base_url(args.url)
    traffic = Traffic(args.environment, random.Random(args.seed))

    if args.backfill:
        history, incidents = backfill_events(traffic, args.backfill, args.events, utc_now())
        seconds = (len(history) - 1) // BACKFILL_BATCH_SIZE * BATCH_INTERVAL_SECONDS
        what = f"{len(history)} past logs over {args.backfill}; takes {seconds} s or more"
    else:
        what = f"live traffic, about {args.rate * EVENTS_PER_JOURNEY:.0f} logs a minute when busy"
        if args.scenario:
            what += f"\n         {args.scenario}: {DESCRIPTIONS[args.scenario]}"

    if args.dry_run:
        sample = history if args.backfill else [
            event for _ in range(300)
            for event in traffic.journey(utc_now(), conditions_for(args.scenario, 0.5))
        ]
        print(f"Target:  {url} (dry run: nothing is sent)\nSending: {what}")
        print(json.dumps(sample[:3], indent=2))
        counts = Counter(event["level"] for event in sample)
        print(f"Levels in a sample of {len(sample)}:",
              " ".join(f"{level}={counts[level]}" for level in LEVELS if counts[level]))
        return

    key = os.environ.get("LOGSHIFT_INGEST_API_KEY", "").strip()
    # The .env key belongs to the local app; never send it anywhere else.
    if not key and is_local(url):
        key = key_from_env_file()
    if not key:
        raise SystemExit("Set LOGSHIFT_INGEST_API_KEY first.")

    confirm_target(url, what, args.yes)
    client = Client(url, key)

    if not args.backfill:
        run_live(args, client, traffic)
        return

    for start, length, name in incidents:
        log(f"HISTORY   {name} on {start.astimezone():%d %b %H:%M}, "
            f"{length // timedelta(minutes=1)} min")
    sender = Sender(client, threading.Event())
    try:
        run_backfill(sender, history)
    except KeyboardInterrupt:
        log("Stopped early.")
    except FatalError as error:
        raise SystemExit(f"ERROR: {error}")
    log(f"DONE      {sender.sent} sent, {sender.rejected} rejected")


if __name__ == "__main__":
    main()
