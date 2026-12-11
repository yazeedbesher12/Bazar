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
