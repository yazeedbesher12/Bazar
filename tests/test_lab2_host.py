"""Available real-network checks using unchanged services and isolated databases."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from tools.lab2.experiments import Probe
from tools.lab2.host_fixture import host_fixture


class HostHTTPIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = host_fixture()
        cls.config = cls.fixture.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.__exit__(None, None, None)

    def test_real_http_health_search_and_info(self):
        for mode, settings in self.config["modes"].items():
            with self.subTest(mode=mode):
                probe = Probe(mode, settings)
                self.assertEqual("frontend", probe.front("GET", "/health")["service"])
                self.assertEqual(2, len(probe.front("GET", "/search/distributed%20systems")))
                self.assertEqual(probe.books(1), probe.front("GET", "/info/1"))

    def test_real_http_manual_invalidation_and_fresh_lookup(self):
        probe = Probe("enabled", self.config["modes"]["enabled"])
        probe.front("GET", "/info/1")
        probe.invalidate(1)
        row_count = len(probe.rows)
        probe.front("GET", "/info/1", phase="fresh_lookup")
        self.assertEqual(row_count + 1, len(probe.rows))
        self.assertEqual(1, probe.rows[-1]["cache_misses"])
        probe.front("GET", "/info/1", phase="cached_lookup")
        self.assertEqual(1, probe.rows[-1]["cache_hits"])

    def test_real_http_purchase_decrements_exactly_once(self):
        probe = Probe("disabled", self.config["modes"]["disabled"])
        before = probe.books(2)
        receipt = probe.front("POST", "/purchase/2", expected=201)
        self.assertEqual("completed", receipt["status"])
        self.assertEqual(before["quantity"] - 1, probe.books(2)["quantity"])

    def test_real_http_concurrent_purchases_and_uncached_lookups(self):
        probe = Probe("disabled", self.config["modes"]["disabled"])
        probe.reset_book(1, 16, 12.5)
        start = Barrier(3)

        def buy():
            start.wait(timeout=10)
            return [probe.front("POST", "/purchase/1", expected=201) for _ in range(4)]

        def read():
            start.wait(timeout=10)
            return [probe.front("GET", "/info/1")["quantity"] for _ in range(16)]

        with ThreadPoolExecutor(max_workers=3) as executor:
            buyers = [executor.submit(buy) for _ in range(2)]
            reading = executor.submit(read)
            receipts = [receipt for buyer in buyers for receipt in buyer.result(timeout=30)]
            self.assertEqual(8, len({receipt["attempt_id"] for receipt in receipts}))
            self.assertTrue(all(8 <= quantity <= 16 for quantity in reading.result(timeout=30)))
        self.assertEqual(8, probe.books(1)["quantity"])
        self.assertEqual(8, probe.front("GET", "/info/1")["quantity"])
