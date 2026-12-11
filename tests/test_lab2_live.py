"""Opt-in tests for a disposable, exclusively used replicated deployment."""

import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Lock
from uuid import uuid4

from tools.lab2.experiments import Probe, validate_config


@unittest.skipUnless(os.environ.get("BAZAR_LIVE_CONFIG"),
                     "Replicated services pending; set BAZAR_LIVE_CONFIG to a disposable fixture JSON")
class ReplicatedIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = validate_config(json.loads(Path(os.environ["BAZAR_LIVE_CONFIG"]).read_text()))
        cls.settings = config["modes"]["enabled"]
        if len(cls.settings["catalog_urls"]) != 2 or len(cls.settings["order_urls"]) != 2:
            raise ValueError("Live verification requires exactly two Catalog and two Order replicas")
        if len(cls.settings.get("order_logs", [])) != 2:
            raise ValueError("Provide both readable Order logs to prove actual replica handling")

    def setUp(self):
        self.probe = Probe("enabled", self.settings)
        self.probe.reset_book(1, 64, 12.5)

    def log_since(self, offset):
        return self.probe.log.read_bytes()[offset:].decode("utf-8", errors="replace")

    def assert_automatic_updates(self, text, minimum=1):
        begins = re.findall(r"CACHE INVALIDATION book_id=1 operation_id=([0-9a-f]{32}) status=pending", text)
        completes = re.findall(r"UPDATE COMPLETE book_id=1 operation_id=([0-9a-f]{32}) status=synchronized", text)
        self.assertGreaterEqual(len(set(begins)), minimum, "Catalog did not automatically invalidate")
        self.assertTrue(set(begins).issubset(set(completes)), "Catalog left incomplete update operations")

    def test_real_catalog_round_robin(self):
        offset = self.probe.log.stat().st_size
        for _ in range(6):
            self.assertEqual([], self.probe.front("GET", f"/search/lab2-probe-{uuid4().hex}"))
        selected = re.findall(r"operation=search selected_replica=(\S+)", self.log_since(offset))
        targets = self.settings.get("catalog_targets", self.settings["catalog_urls"])
        self.assertEqual(6, len(selected))
        self.assertEqual(set(targets), set(selected))
        self.assertTrue(all(selected[index] != selected[index + 1] for index in range(5)))

    def test_real_order_round_robin_and_purchase_invalidation(self):
        self.probe.front("GET", "/info/1")
        offset = self.probe.log.stat().st_size
        receipts = [self.probe.front("POST", "/purchase/1", expected=201) for _ in range(4)]
        self.assertEqual(4, len({receipt["attempt_id"] for receipt in receipts}))
        text = self.log_since(offset)
        selected = re.findall(r"operation=purchase selected_replica=(\S+)", text)
        targets = self.settings.get("order_targets", self.settings["order_urls"])
        self.assertEqual(4, len(selected))
        self.assertEqual(set(targets), set(selected))
        self.assertTrue(all(selected[index] != selected[index + 1] for index in range(3)))
        logs = dict(zip(targets, self.settings["order_logs"]))
        for target, receipt in zip(selected, receipts):
            self.assertIn(receipt["attempt_id"], Path(logs[target]).read_text(encoding="utf-8"))
        self.assert_automatic_updates(text, minimum=4)
        self.assertEqual(60, self.probe.books(1)["quantity"])
        self.assertEqual(self.probe.books(1), self.probe.front("GET", "/info/1"))

    def test_catalog_update_synchronizes_price_stock_and_invalidates(self):
        self.probe.front("GET", "/info/1")
        offset = self.probe.log.stat().st_size
        self.probe.call("PATCH", self.settings["catalog_urls"][0], "/update/1",
                        payload={"price": 17.25, "quantity_delta": 3})
        after = self.probe.books(1)
        self.assertEqual((17.25, 67), (after["price"], after["quantity"]))
        self.assert_automatic_updates(self.log_since(offset))
        self.assertEqual(after, self.probe.front("GET", "/info/1"))

    def test_concurrent_purchases_and_lookups(self):
        self.probe.front("GET", "/info/1")
        offset = self.probe.log.stat().st_size
        start = Barrier(3)
        progress_lock = Lock()
        completed = 0

        def purchases():
            nonlocal completed
            start.wait(timeout=10)
            receipts = []
            for _ in range(4):
                receipts.append(self.probe.front("POST", "/purchase/1", expected=201))
                with progress_lock:
                    completed += 1
            return receipts

        def lookups():
            import requests
            start.wait(timeout=10)
            results = []
            for _ in range(32):
                with progress_lock:
                    completed_before_read = completed
                response = requests.get(self.settings["frontend_url"] + "/info/1", timeout=(2, 60))
                self.assertIn(response.status_code, (200, 503))
                data = response.json()
                if response.status_code == 200:
                    self.assertTrue(56 <= data["quantity"] <= 64 - completed_before_read,
                                    "Lookup returned stock predating an acknowledged purchase")
                    self.assertEqual(12.5, data["price"])
                else:
                    self.assertEqual("consistency_unavailable", data["error"]["code"])
                results.append(response.status_code)
            return results

        with ThreadPoolExecutor(max_workers=3) as executor:
            buyers = [executor.submit(purchases) for _ in range(2)]
            reading = executor.submit(lookups)
            receipts = [receipt for buyer in buyers for receipt in buyer.result(timeout=180)]
            self.assertEqual(8, len({receipt["attempt_id"] for receipt in receipts}))
            self.assertEqual(32, len(reading.result(timeout=180)))
        self.assert_automatic_updates(self.log_since(offset), minimum=8)
        self.assertEqual(56, self.probe.books(1)["quantity"])
        self.assertEqual(self.probe.books(1), self.probe.front("GET", "/info/1"))

    def test_live_protocol_blocks_and_resumes(self):
        op = uuid4().hex
        self.probe.front("GET", "/info/1")
        self.probe.front("POST", "/cache/updates/1/begin", payload={"operation_id": op})
        self.addCleanup(self.probe.front, "POST", "/cache/updates/1/complete",
                        payload={"operation_id": op, "outcome": "rolled_back"})
        blocked = self.probe.front("GET", "/info/1", expected=503)
        self.assertEqual("consistency_unavailable", blocked["error"]["code"])
        self.probe.front("POST", "/cache/updates/1/complete",
                         payload={"operation_id": op, "outcome": "rolled_back"})
        self.assertEqual(self.probe.books(1), self.probe.front("GET", "/info/1"))
