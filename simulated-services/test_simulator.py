"""python -m unittest discover -s simulated-services"""

import contextlib
import io
import json
import random
import threading
import unittest
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import sender as sender_module
import simulate
from scenarios import DESCRIPTIONS, conditions_for
from sender import Client, FatalError, Heartbeats, Retry, Sender, is_local
from traffic import ORDER, PAYMENT, Conditions, Traffic

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


class FakeLogShift:
    """A server that answers with queued replies, then stores batches."""

    def __init__(self):
        fake = self
        self.replies = []  # (status, body, headers); "drop" closes the connection
        self.stored = []
        self.requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((self.path, dict(self.headers), payload))
                reply = fake.replies.pop(0) if fake.replies else (201, b"{}", {})
                if callable(reply):
                    reply = reply(payload)
                if reply == "drop":
                    self.close_connection = True
                    return
                status, body, headers = reply
                if status == 201:
                    fake.stored.extend(payload.get("logs", []))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def events(count):
    return [{"event_id": f"evt-{n}"} for n in range(count)]


def json_reply(status, body, headers=None):
    return status, json.dumps(body).encode(), headers or {}


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeLogShift()
        self.addCleanup(self.fake.close)
        self.stop = threading.Event()
        self.sender = Sender(Client(self.fake.url, "key"), self.stop, interval=0)
        for target in (
            patch.object(self.stop, "wait", return_value=False),
            patch.object(sender_module, "log"),
        ):
            mock = target.start()
            self.addCleanup(target.stop)
            if target.attribute == "wait":
                self.waits = mock

    def ids(self):
        return [event["event_id"] for event in self.fake.stored]

    def test_sends_a_batch_with_the_key(self):
        self.sender.deliver(events(3))
        path, headers, _ = self.fake.requests[0]
        self.assertEqual(path, "/api/v1/logs/batch/")
        self.assertEqual(headers["X-Api-Key"], "key")
        self.assertEqual(self.sender.sent, 3)

    def test_retries_after_errors_and_dropped_connections(self):
        self.fake.replies = [(502, b"<html>", {}), "drop", (503, b"", {})]
        self.assertTrue(self.sender.deliver_with_retry(events(2)))
        self.assertEqual(self.ids(), ["evt-0", "evt-1"])
        self.assertEqual(self.waits.call_count, 3)

    def test_waits_as_long_as_the_rate_limit_says(self):
        self.fake.replies = [(429, b"{}", {"Retry-After": "41"})]
        self.sender.deliver_with_retry(events(1))
        self.assertEqual(self.waits.call_args.args[0], 41)

    def test_nothing_listening_is_retried(self):
        client = Client("http://127.0.0.1:9", "key")
        with self.assertRaises(Retry):
            client.post("/x", {}, timeout=3)

    def test_one_bad_event_does_not_lose_the_batch(self):
        self.fake.replies = [json_reply(400, {"errors": [{}, {"level": ["bad"]}, {}]})]
        self.sender.deliver(events(3))
        self.assertEqual(self.ids(), ["evt-0", "evt-2"])
        self.assertEqual((self.sender.sent, self.sender.rejected), (2, 1))

    def test_lost_reply_does_not_duplicate_or_reject(self):
        taken = {"event_id": ["A log event with this event_id already exists."]}
        self.fake.replies = [json_reply(400, {"errors": [taken, taken]})]
        self.sender.deliver(events(2))
        self.assertEqual((self.sender.sent, self.sender.rejected), (2, 0))
        self.assertEqual(self.ids(), [])

    def test_too_large_is_split(self):
        self.fake.replies = [lambda p: (413, b"", {})] + [
            lambda p: (413, b"", {}) if len(p["logs"]) > 2 else (201, b"{}", {})
        ] * 6
        self.sender.deliver(events(8))
        self.assertEqual(sorted(self.ids()), sorted(e["event_id"] for e in events(8)))

    def test_retry_after_a_partial_send_only_resends_the_rest(self):
        self.fake.replies = [(413, b"", {}), (201, b"{}", {}), (502, b"", {})]
        self.assertTrue(self.sender.deliver_with_retry(events(4)))
        self.assertEqual(self.ids(), ["evt-0", "evt-1", "evt-2", "evt-3"])
        self.assertEqual(self.sender.sent, 4)

    def test_unusable_replies_do_not_crash(self):
        self.fake.replies = [(201, b"not json", {}), (400, b"not json", {}), (400, b"[]", {})]
        for _ in range(3):
            self.sender.deliver(events(1))
        self.assertEqual((self.sender.sent, self.sender.rejected), (1, 2))

    def test_wrong_key_stops(self):
        self.fake.replies = [(401, b"{}", {})]
        with self.assertRaises(FatalError):
            self.sender.deliver(events(1))

    def test_redirects_are_not_followed(self):
        self.fake.replies = [(302, b"", {"Location": self.fake.url + "/elsewhere"})]
        with self.assertRaises(FatalError):
            self.sender.deliver(events(1))
        self.assertEqual(len(self.fake.requests), 1)

    def test_stopping_keeps_undelivered_events_in_order(self):
        self.sender.add(events(5)[3:])
        self.fake.replies = [(503, b"", {})]
        self.waits.return_value = True
        self.assertFalse(self.sender.deliver_with_retry(events(3)))
        self.assertEqual([e["event_id"] for e in self.sender.queue],
                         ["evt-0", "evt-1", "evt-2", "evt-3", "evt-4"])
        self.assertEqual(self.sender.flush(), 0)
        self.assertEqual(len(self.ids()), 5)

    def test_flush_gives_up_at_its_deadline(self):
        self.sender.add(events(2))
        self.fake.replies = [(429, b"", {"Retry-After": "60"})]
        self.assertEqual(self.sender.flush(seconds=1), 2)

    def test_queue_is_bounded_and_drops_the_oldest(self):
        with patch.object(sender_module, "MAX_QUEUE", 3):
            self.sender.add(events(5))
        self.assertEqual([e["event_id"] for e in self.sender.queue], ["evt-2", "evt-3", "evt-4"])
        self.assertEqual(self.sender.dropped, 2)

    def test_heartbeats_skip_a_service_that_is_down(self):
        beats = Heartbeats(Client(self.fake.url, "key"), self.stop, ["a", "b"], "dev",
                           version=lambda s: "1", is_down=lambda s: s == "b")
        self.waits.return_value = True
        self.fake.replies = [(502, b"", {})]  # must not raise
        beats.run()
        self.assertEqual([r[2]["service_name"] for r in self.fake.requests], ["a"])


class TrafficTests(unittest.TestCase):
    def make(self, count=2000, conditions=None, seed=1):
        traffic = Traffic(rng=random.Random(seed))
        return [traffic.journey(NOW, conditions or Conditions()) for _ in range(count)]

    def flat(self, *args, **kwargs):
        return [event for journey in self.make(*args, **kwargs) for event in journey]

    def error_rate(self, found, service=None):
        found = [e for e in found if service in (None, e["service_name"])]
        return sum(e["level"] in ("ERROR", "CRITICAL") for e in found) / len(found)

    def test_normal_traffic_is_mostly_healthy(self):
        self.assertLess(self.error_rate(self.flat()), 0.02)
        self.assertGreater(self.error_rate(self.flat()), 0.001)

    def test_a_journey_is_one_trace_with_linked_spans(self):
        services = set()
        for journey in self.make():
            self.assertEqual(len({e["correlation"]["trace_id"] for e in journey}), 1)
            spans = {e["correlation"]["span_id"] for e in journey}
            for event in journey:
                self.assertIn(event["correlation"].get("parent_span_id"), spans | {None})
            services.add(frozenset(e["service_name"] for e in journey))
        self.assertIn(3, {len(names) for names in services})

    def test_events_are_consistent_and_fit_the_api(self):
        for event in self.flat():
            failed = event["performance"]["status_code"] >= 400
            self.assertEqual(event["performance"]["outcome"], "failure" if failed else "success")
            if event["level"] in ("ERROR", "CRITICAL"):
                self.assertTrue(failed)
                self.assertTrue(event["exception"])
            self.assertLessEqual(len(event["event_id"]), 64)
            self.assertNotIn("{", event["message"])
            self.assertNotIn("elapsed_ms", event)

    def test_events_are_in_time_order_and_never_in_the_future(self):
        for journey in self.make(500):
            times = [datetime.fromisoformat(e["timestamp"]) for e in journey]
            self.assertEqual(times, sorted(times))
            self.assertLessEqual(times[-1], NOW)

    def test_a_seed_repeats_the_run_with_new_event_ids(self):
        first, second = self.flat(50, seed=7), self.flat(50, seed=7)
        self.assertEqual([e["message"] for e in first], [e["message"] for e in second])
        ids = {e["event_id"] for e in first + second}
        self.assertEqual(len(ids), len(first) + len(second))

    def test_payment_outage_hits_payment_and_order(self):
        found = self.flat(conditions=conditions_for("payment-outage", 0.5))
        self.assertGreater(self.error_rate(found, PAYMENT), 0.25)
        self.assertGreater(self.error_rate(found, ORDER), 0.2)
        self.assertLess(self.error_rate(found, "auth-service"), 0.02)

    def test_bad_deploy_changes_version_and_rolls_back(self):
        found = self.flat(conditions=conditions_for("bad-deploy", 0.5))
        self.assertEqual({e["service_version"] for e in found if e["service_name"] == ORDER}, {"2.4.0"})
        self.assertGreater(self.error_rate(found, ORDER), 0.25)
        self.assertIn("CRITICAL", {e["level"] for e in found})
        self.assertEqual(conditions_for("bad-deploy", 1).version(ORDER), "2.3.0")

    def test_service_down_logs_nothing_and_breaks_orders(self):
        found = self.flat(conditions=conditions_for("service-down", 0.5))
        self.assertNotIn(PAYMENT, {e["service_name"] for e in found})
        self.assertGreater(self.error_rate(found, ORDER), 0.2)

    def test_slow_db_raises_latency(self):
        def p95(found):
            values = sorted(e["performance"]["duration_ms"] for e in found)
            return values[int(len(values) * 0.95)]
        self.assertGreater(p95(self.flat(conditions=conditions_for("slow-db", 0.5))),
                           3 * p95(self.flat()))

    def test_every_scenario_is_normal_outside_its_time(self):
        for name in DESCRIPTIONS:
            for progress in (-0.1, 1, 2):
                self.assertEqual(conditions_for(name, progress), Conditions())


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.period = timedelta(days=7)
        self.events, self.incidents = simulate.backfill_events(
            Traffic(rng=random.Random(4)), self.period, 4000, NOW)

    def test_size_order_and_range(self):
        times = [datetime.fromisoformat(e["timestamp"]) for e in self.events]
        self.assertEqual(times, sorted(times))
        self.assertTrue(4000 <= len(times) < 4100)
        self.assertGreaterEqual(times[0], NOW - self.period - timedelta(minutes=1))
        self.assertLessEqual(times[-1], NOW)

    def test_the_last_hour_is_calm(self):
        self.assertEqual(len(self.incidents), 3)
        for start, length, _ in self.incidents:
            self.assertLessEqual(start + length, NOW - timedelta(hours=1))
            self.assertGreaterEqual(start, NOW - self.period)

    def test_short_backfill_has_no_incident(self):
        _, incidents = simulate.backfill_events(
            Traffic(rng=random.Random(1)), timedelta(hours=1), 100, NOW)
        self.assertEqual(incidents, [])


class DefaultRuleTests(unittest.TestCase):
    """Would LogShift's default error-rate rules fire at the default rate?"""

    RULES = ((300, 10, 0.20), (900, 20, 0.10))

    def fired(self, scenario):
        traffic = Traffic(rng=random.Random(11))
        by_service = defaultdict(list)
        second = 0.0
        while second < 1800:
            conditions = conditions_for(scenario, (second - 600) / 600)
            for event in traffic.journey(NOW, conditions):
                by_service[event["service_name"]].append(
                    (second, event["level"] in ("ERROR", "CRITICAL")))
            second += traffic.rng.expovariate(8 * conditions.rate / 60)

        fired = set()
        for service, found in by_service.items():
            for minute in range(1, 31):
                for window, minimum, share in self.RULES:
                    seen = [bad for at, bad in found if minute * 60 - window < at <= minute * 60]
                    if len(seen) >= minimum and sum(seen) / len(seen) >= share:
                        fired.add(service)
        return fired

    def test_alerts_by_scenario(self):
        self.assertEqual(self.fired(None), set())
        self.assertEqual(self.fired("traffic-spike"), set())
        self.assertLessEqual({ORDER, PAYMENT}, self.fired("payment-outage"))
        for scenario in ("slow-db", "bad-deploy", "service-down"):
            self.assertIn(ORDER, self.fired(scenario), scenario)


class TargetTests(unittest.TestCase):
    def test_only_port_8000_here_counts_as_local(self):
        self.assertTrue(is_local("http://localhost:8000"))
        for url in ("http://localhost:8001", "http://localhost", "https://logs.example",
                    "https://localhost.example:8000"):
            self.assertFalse(is_local(url), url)

    def test_addresses(self):
        self.assertEqual(simulate.base_url("http://localhost:8001/api/v1/logs/"), "http://localhost:8001")
        for bad in ("http://logs.example", "ftp://x", "localhost:8000", "https://a:b@logs.example"):
            with self.assertRaises(SystemExit):
                simulate.base_url(bad)

    def run_main(self, *argv, env=None):
        with patch.dict("os.environ", env or {}, clear=True), \
                patch.object(simulate, "run_live") as live, \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                simulate.main(list(argv))
            except SystemExit:
                pass
        return live

    def test_other_targets_need_a_yes(self):
        key = {"LOGSHIFT_INGEST_API_KEY": "k"}
        url = ("--url", "http://localhost:8001")
        with patch.object(simulate.sys, "stdin") as stdin, patch("builtins.input") as answer:
            stdin.isatty.return_value = True
            for text, sent in (("", False), ("y", False), ("yes", True)):
                answer.return_value = text
                self.assertEqual(self.run_main(*url, env=key).called, sent, text)
            answer.side_effect = EOFError
            self.assertFalse(self.run_main(*url, env=key).called)
            stdin.isatty.return_value = False
            self.assertFalse(self.run_main(*url, env=key).called)
        self.assertTrue(self.run_main(*url, "--yes", env=key).called)

    def test_env_file_key_is_only_used_locally(self):
        with patch.object(simulate, "key_from_env_file", return_value="local-key") as read:
            self.assertFalse(self.run_main("--url", "https://logs.example", "--yes").called)
            read.assert_not_called()
            live = self.run_main("--url", "http://localhost:8000")
            self.assertEqual(live.call_args.args[1].api_key, "local-key")

    def test_durations(self):
        self.assertEqual(simulate.parse_duration("90s"), timedelta(seconds=90))
        self.assertEqual(simulate.parse_duration("7d"), timedelta(days=7))
        for bad in ("7", "0m", "-1h", "x", "1w"):
            with self.assertRaises(Exception):
                simulate.parse_duration(bad)


if __name__ == "__main__":
    unittest.main()
