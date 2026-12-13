"""Tests for experiment tooling, separate from production service tests."""

import tempfile
import unittest
import requests
from pathlib import Path
from unittest import mock

from tools.lab2.experiments import (
    ConfigurationError, Probe, cache_events, summarize, validate_config, write_csv,
)


def config():
    return {"disposable": True, "scope": "single-replica-host", "modes": {
        mode: {"frontend_url": f"http://localhost:{5000 + index}",
               "catalog_urls": ["http://localhost:5001"],
               "order_urls": ["http://localhost:5002"], "frontend_log": "frontend.log"}
        for index, mode in enumerate(("enabled", "disabled"))}}


class ExperimentUnitTests(unittest.TestCase):
    def test_non_disposable_config_is_rejected(self):
        value = config()
        value["disposable"] = False
        with self.assertRaises(ConfigurationError):
            validate_config(value)

    def test_comparisons_require_both_modes_and_distinct_frontends(self):
        value = config()
        value["modes"]["disabled"]["frontend_url"] = value["modes"]["enabled"]["frontend_url"]
        with self.assertRaises(ConfigurationError):
            validate_config(value)
        del value["modes"]["disabled"]
        with self.assertRaises(ConfigurationError):
            validate_config(value)

    def test_cache_events_are_measured_from_log_records(self):
        text = ("INFO CACHE HIT book_id=1\nINFO CACHE MISS book_id=2\n"
                "INFO CACHE EVICTION book_id=3\nINFO CACHE INVALIDATION book_id=1\n"
                "INFO UPDATE COMPLETE book_id=1 status=synchronized\n")
        self.assertEqual({"cache_hits": 1, "cache_misses": 1,
                          "invalidations": 1, "completions": 1}, cache_events(text))
        self.assertEqual(0, cache_events("frontend operation=info status=200")["cache_hits"])

    def test_summary_excludes_failed_requests_and_reports_hit_ratio(self):
        rows = [
            {"mode": "enabled", "phase": "lookup_workload", "elapsed_ms": 2,
             "status": 200, "expected_status": 200, "cache_hits": 1, "cache_misses": 0},
            {"mode": "enabled", "phase": "lookup_workload", "elapsed_ms": 6,
             "status": 200, "expected_status": 200, "cache_hits": 0, "cache_misses": 1},
            {"mode": "enabled", "phase": "lookup_workload", "elapsed_ms": 100,
             "status": 503, "expected_status": 200, "cache_hits": 0, "cache_misses": 0},
        ]
        result = summarize(rows)[0]
        self.assertEqual(4, result["mean_ms"])
        self.assertEqual(2, result["samples"])
        self.assertEqual(1, result["failures"])
        self.assertEqual(50, result["hit_ratio_pct"])

    def test_csv_round_trip_preserves_raw_measurements(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raw.csv"
            write_csv(path, [{"mode": "enabled", "elapsed_ms": 1.25, "path": "/info/1"}])
            self.assertIn("1.25", path.read_text())
            self.assertIn("/info/1", path.read_text())

    def test_failed_network_measurement_is_retained_and_never_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "frontend.log"
            log.write_text("")
            probe = Probe("enabled", {"frontend_log": str(log), "frontend_url": "http://localhost:5000"})
            with mock.patch("requests.request", side_effect=requests.ConnectionError("offline")) as http:
                with self.assertRaises(requests.ConnectionError):
                    probe.front("POST", "/purchase/1", expected=201, phase="purchase")
                http.assert_called_once()
            self.assertEqual(1, len(probe.rows))
            self.assertEqual(0, probe.rows[0]["status"])
            self.assertEqual(1, summarize(probe.rows)[0]["failures"])


if __name__ == "__main__":
    unittest.main()
class AutomaticBenchmarkTests(unittest.TestCase):
    def test_missing_persisted_purchase_fails_workload(self):
        from tools.lab2.benchmark import mode_workload
        probe = mock.Mock()
        probe.settings = {"catalog_urls": ["http://c1", "http://c2"], "order_urls": ["http://o1"]}
        probe.books.return_value = {"quantity": 20, "price": 12.5}
        probe.front.return_value = {"attempt_id": "a" * 32}
        # Skip setup query loops and the update loop to isolate receipt validation.
        probe.call.return_value = {}
        probe.books.return_value = {"quantity": 20, "price": 12.5}
        with mock.patch("tools.lab2.benchmark.range", side_effect=[range(1, 5), range(1, 5), [], [], [], [], [0]]):
            with self.assertRaisesRegex(RuntimeError, "Purchase attempt missing"):
                mode_workload(probe, 1, 0, True)


class LogCaptureTests(unittest.TestCase):
    def test_delayed_log_is_collected_after_latency_timer(self):
        from threading import Timer
        import json
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "front.log"
            log.write_text("")
            settings = {"frontend_url": "http://front", "frontend_log": str(log),
                        "wait_for_access_log": True}
            response = mock.Mock(status_code=200)
            response.json.return_value = {"ok": True}
            timer = Timer(0.08, lambda: log.write_text('CACHE HIT book_id=1\n"GET /info/1 HTTP/1.1" 200\n'))
            timer.start()
            try:
                probe = Probe("enabled", settings)
                with mock.patch("requests.request", return_value=response):
                    probe.front("GET", "/info/1", phase="lookup")
                self.assertEqual(1, probe.rows[0]["cache_hits"])
                self.assertLess(probe.rows[0]["elapsed_ms"], 70)
            finally:
                timer.join()


class AuthenticatedProbeTests(unittest.TestCase):
    def test_callback_credential_is_loaded_from_environment(self):
        import os
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "frontend.log"
            log.write_text("")
            settings = {"frontend_url": "http://front", "frontend_log": str(log),
                        "frontend_token_env": "BAZAR_TEST_FRONTEND_TOKEN"}
            with mock.patch.dict(os.environ, {"BAZAR_TEST_FRONTEND_TOKEN": "private-test-value"}):
                with mock.patch("requests.request", return_value=mock.Mock(status_code=200, json=lambda: {})) as http:
                    Probe("enabled", settings).front("POST", "/cache/updates/1/begin")
                    self.assertEqual({"X-Frontend-Token": "private-test-value"}, http.call_args.kwargs["headers"])


class RestVerificationTests(unittest.TestCase):
    def fixture(self, directory):
        from tools.lab2.rest_checks import RestChecks
        value = config()
        value["modes"]["enabled"]["catalog_urls"] = ["http://c1", "http://c2"]
        value["modes"]["enabled"]["order_urls"] = ["http://o1", "http://o2"]
        check = RestChecks(value, directory)
        operation = {"state": "done", "envelope": {"operation_id": "a" * 32, "status": 200,
                     "command": {"book_id": 1, "delta": -1, "cents": None},
                     "before": {"quantity": 2, "version": 0}, "after": {"quantity": 1, "version": 1}}}
        catalog = {"books": [{"id": 1, "quantity": 1, "version": 1}], "sequence": 1, "blocked": []}
        orders = {"attempts": [{"attempt_id": "a" * 32, "book_id": 1, "status": "completed"}], "events": ["event"]}
        def get(url, path, kind=None):
            if path == "/ready": return {"state": "ready"}
            if path.endswith("recovery/state"): return {"state": "ready", "operations": []}
            if path == "/internal/catalog/snapshot": return catalog
            if path == "/internal/catalog/operations": return {"operations": [operation]}
            if path.startswith("/internal/catalog/operations/"): return operation
            return orders
        check.get = mock.Mock(side_effect=get)
        return check, operation, catalog, orders

    def test_agreement_and_single_decrement_are_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            check, operation, _, _ = self.fixture(directory)
            check.purchase({"attempt_id": "a" * 32, "book_id": 1})
            result = check.checkpoint("after-purchase")
            self.assertEqual(1, result["verified_benchmark_purchases"])
            self.assertTrue((Path(directory) / "consistency.json").exists())
            with self.assertRaisesRegex(RuntimeError, "duplicate"):
                check.purchase({"attempt_id": "a" * 32, "book_id": 1})

    def test_unresolved_or_negative_fixture_fails_closed(self):
        for fault in ("journal", "stock", "order"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                check, op, catalog, orders = self.fixture(directory)
                if fault == "journal": op["state"] = "committed"
                if fault == "stock": catalog["books"][0]["quantity"] = -1
                if fault == "order": orders["attempts"][0]["status"] = "unknown"
                with self.assertRaises(RuntimeError): check.checkpoint(fault)

    def test_disagreement_is_not_counted_as_success(self):
        with tempfile.TemporaryDirectory() as directory:
            check, _, _, _ = self.fixture(directory)
            original = check.get.side_effect
            def disagree(url, path, kind=None):
                if url == "http://o2": return {"attempts": [], "events": []}
                return original(url, path, kind)
            check.get.side_effect = disagree
            with self.assertRaisesRegex(RuntimeError, "disagreement"): check.checkpoint("mismatch")
            self.assertFalse(check.output.exists())

    def test_wrong_decrement_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            check, op, _, _ = self.fixture(directory)
            op["envelope"]["after"]["quantity"] = 0
            with self.assertRaisesRegex(RuntimeError, "single committed"):
                check.purchase({"attempt_id": "a" * 32, "book_id": 1})

    def test_log_timeout_retains_http_measurement(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "front.log"
            log.write_text("")
            probe = Probe("enabled", {"frontend_url": "http://front", "frontend_log": str(log), "wait_for_access_log": True})
            with mock.patch("requests.request", return_value=mock.Mock(status_code=200)), mock.patch(
                    "tools.lab2.experiments.time.monotonic", side_effect=[0, 3]):
                with self.assertRaisesRegex(RuntimeError, "captured access log"):
                    probe.front("GET", "/info/1", phase="lookup")
            self.assertEqual(1, len(probe.rows))
            self.assertEqual(200, probe.rows[0]["status"])


class ResultAuditTests(unittest.TestCase):
    def test_failed_run_cannot_be_certified(self):
        import json
        from tools.lab2.audit_results import audit
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "metadata.json").write_text(json.dumps({"status": "failed"}))
            with self.assertRaisesRegex(ValueError, "incomplete or failed"):
                audit(directory)

    def test_corrupted_summary_cannot_be_certified(self):
        import json
        from tools.lab2.audit_results import audit, PHASES
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "metadata.json").write_text(json.dumps({"status": "completed", "rounds": 1, "repetitions_per_round": 2}))
            rows = [dict(mode=mode, phase=phase, round=0, iteration=i, status=200, expected_status=200,
                         elapsed_ms=2 + i, cache_hits=0, cache_misses=0, invalidations=0, completions=0)
                    for mode in ("enabled", "disabled") for phase in sorted(PHASES) for i in range(2)]
            for row in rows:
                if row["mode"] == "enabled":
                    row["cache_hits"] = int(row["phase"] in ("lookup_workload", "lookup_repeat"))
                    row["cache_misses"] = int(row["phase"] in ("post_invalidation_lookup", "automatic_post_update_lookup"))
            write_csv(root / "measurements.csv", rows)
            summary = summarize(rows)
            summary[0]["mean_ms"] = 10000
            write_csv(root / "summary.csv", summary)
            with self.assertRaisesRegex(ValueError, "statistic disagrees"):
                audit(root)
