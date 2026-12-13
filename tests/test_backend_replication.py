"""Replicated host HTTP and injected failures, using only temporary databases."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from unittest import mock
from uuid import uuid4

import requests
from werkzeug.serving import make_server

from catalog.replication import CatalogStore, ConsistencyError
from tests import test_lab2_live
from tools.lab2.host_fixture import service


class ReplicatedHostTests(test_lab2_live.ReplicatedIntegrationTests):
    """Also run the existing five live deployment checks against this host fixture."""

    __unittest_skip__ = False

    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        names = ("frontend", "disabled", "catalog1", "catalog2", "order1", "order2")
        servers = {name: make_server("127.0.0.1", 0, None, threaded=True) for name in names}
        for server in servers.values():
            stack.callback(server.server_close)
        urls = {name: f"http://127.0.0.1:{server.server_port}" for name, server in servers.items()}
        cls.primary = directory / "catalog1.sqlite3"
        cls.mirror = directory / "catalog2.sqlite3"
        catalogs = [urls["catalog1"], urls["catalog2"]]
        orders = [urls["order1"], urls["order2"]]
        cls.frontends = [urls["frontend"], urls["disabled"]]
        logs = {}
        for name in names:
            if name.startswith("catalog"):
                kind = "catalog"
                env = {"CATALOG_PRIMARY_PATH": str(cls.primary), "CATALOG_MIRROR_PATH": str(cls.mirror),
                       "CATALOG_DB_PATH": str(cls.primary if name == "catalog1" else cls.mirror),
                       "CATALOG_FRONTEND_URLS": ",".join(cls.frontends)}
            elif name.startswith("order"):
                kind = "order"
                env = {"ORDER_DB_PATH": str(directory / "orders.sqlite3"),
                       "CATALOG_URL": catalogs[0 if name == "order1" else 1]}
            else:
                kind = "frontend"
                env = {"CATALOG_URLS": ",".join(catalogs), "ORDER_URLS": ",".join(orders),
                       "CACHE_ENABLED": str(name == "frontend"), "FRONTEND_FORWARD_LIMIT": "3"}
            location = directory / name
            location.mkdir()
            _, logs[name] = stack.enter_context(service(location, kind, env, servers[name]))
        cls.settings = {"catalog_urls": catalogs, "order_urls": orders,
                        "frontend_url": cls.frontends[0], "frontend_log": logs["frontend"],
                        "order_logs": [logs["order1"], logs["order2"]]}

    def patch(self, key, payload, index=0):
        return requests.patch(self.settings["catalog_urls"][index] + "/update/1",
                              json=payload, headers={"Idempotency-Key": key}, timeout=10)

    def test_seeded_books_and_topics(self):
        for url in self.settings["catalog_urls"]:
            for topic, ids in (("computer science", [5, 6]), ("regional interest", [7])):
                books = self.probe.call("GET", url, "/search/" + topic)
                self.assertEqual(ids, [b["id"] for b in books])
            for i, title in enumerate(("How to finish Project 3 on time", "Why theory classes are so hard.",
                                       "Spring in the Pioneer Valley"), 5):
                self.assertEqual(title, self.probe.call("GET", url, f"/info/{i}")["title"])
        for path in (self.primary, self.mirror):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(list(range(1, 8)), [r[0] for r in db.execute("SELECT id FROM books ORDER BY id")])

    def test_concurrent_replay_and_conflict(self):
        key = uuid4().hex
        for url in self.frontends:
            self.probe.call("GET", url, "/info/1")
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda i: self.patch(key, {"quantity_delta": -1, "price": 2}, i), [0, 1]))
        self.assertEqual([200, 200], [r.status_code for r in responses])
        self.assertEqual(responses[0].json(), responses[1].json())
        self.assertEqual(409, self.patch(key, {"quantity_delta": 4}).status_code)
        other_book = requests.patch(self.settings["catalog_urls"][1] + "/update/2",
                                    json={"price": 2}, headers={"Idempotency-Key": key}, timeout=10)
        self.assertEqual(409, other_book.status_code)
        for url in self.frontends:
            book = self.probe.call("GET", url, "/info/1")
            self.assertEqual((2, 63), (book["price"], book["quantity"]))
            self.assertEqual(self.probe.books(1), book)

    def test_purchase_replay_across_orders_and_inspection(self):
        key = uuid4().hex
        url = self.settings["frontend_url"] + "/purchase/1"
        headers = {"Idempotency-Key": key}
        first = requests.post(url, headers=headers, timeout=10)
        second = requests.post(url, headers=headers, timeout=10)
        self.assertEqual((201, 201), (first.status_code, second.status_code))
        self.assertEqual(first.json(), second.json())
        for order in self.settings["order_urls"]:
            self.assertEqual(first.json(), self.probe.call("GET", order, "/attempts/" + key))
        self.assertEqual(63, self.probe.books(1)["quantity"])

    def test_concurrent_orders_cannot_oversell(self):
        self.probe.reset_book(1, 3, 1)
        def buy(i):
            return requests.post(self.settings["order_urls"][i % 2] + "/purchase/1", timeout=15)
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(buy, range(8)))
        self.assertCountEqual([201] * 3 + [409] * 5, [r.status_code for r in results])
        self.assertEqual(0, self.probe.books(1)["quantity"])
        for r in results:
            key = (r.json() if r.ok else r.json()["error"])["attempt_id"]
            for url in self.settings["order_urls"]:
                row = self.probe.call("GET", url, "/attempts/" + key)
                self.assertEqual("completed" if r.ok else "failed", row["status"])

    def test_partial_replica_failure_stays_blocked(self):
        key = uuid4().hex
        payload = {"quantity_delta": -1, "price": 9}
        with closing(sqlite3.connect(self.mirror)) as db:
            db.execute("CREATE TRIGGER inject BEFORE UPDATE ON books BEGIN SELECT RAISE(ABORT,'injected'); END")
            try:
                self.assertEqual(503, self.patch(key, payload).status_code)
                self.assertEqual(64, self.probe.books(1)["quantity"])
                self.assertEqual(12.5, self.probe.books(1)["price"])
                for url in self.frontends:
                    self.probe.call("GET", url, "/info/1", expected=503)
            finally:
                db.execute("DROP TRIGGER inject")
        self.assertEqual(200, self.patch(key, payload, 1).status_code)
        self.assertEqual(63, self.probe.books(1)["quantity"])

    def test_rejected_combined_update_replays_without_changing_either_replica(self):
        key = uuid4().hex
        payload = {"quantity_delta": -65, "price": 1}
        for index in (0, 1):
            result = self.patch(key, payload, index)
            self.assertEqual(409, result.status_code)
            self.assertEqual("insufficient_stock", result.json()["error"]["code"])
        book = self.probe.books(1)
        self.assertEqual((12.5, 64), (book["price"], book["quantity"]))
        for url in self.frontends:
            self.assertEqual(book, self.probe.call("GET", url, "/info/1"))

    def test_divergent_replica_blocks_until_reconciled(self):
        key = uuid4().hex
        with closing(sqlite3.connect(self.mirror)) as db:
            with db:
                db.execute("UPDATE books SET quantity=0 WHERE id=1")
            try:
                self.assertEqual(503, self.patch(key, {"price": 8}).status_code)
                for url in self.frontends:
                    self.probe.call("GET", url, "/info/1", expected=503)
            finally:
                with db:
                    db.execute("UPDATE books SET quantity=64 WHERE id=1")
        self.assertEqual(200, self.patch(key, {"price": 8}).status_code)
        self.assertEqual(self.probe.books(1), self.probe.front("GET", "/info/1"))

    def test_invalid_begin_ack_prevents_any_write(self):
        key = uuid4().hex
        post = requests.post
        def malformed(url, **kwargs):
            response = post(url, **kwargs)
            if url.endswith("/begin"):
                response._content = b'{"status":"pending"}'
            return response
        with mock.patch("catalog.replication.requests.post", side_effect=malformed):
            self.assertEqual(503, self.patch(key, {"price": 5}).status_code)
        self.assertEqual(12.5, self.probe.books(1)["price"])
        self.probe.front("GET", "/info/1", expected=503)
        self.assertEqual(200, self.patch(key, {"price": 5}).status_code)

    def test_lost_completion_marks_order_unknown_and_never_buys_again(self):
        key = uuid4().hex
        post = requests.post
        def lose_ack(url, **kwargs):
            response = post(url, **kwargs)
            if url.endswith("/complete"):
                response.close()
                raise requests.Timeout("injected after Frontend accepted completion")
            return response
        with mock.patch("catalog.replication.requests.post", side_effect=lose_ack):
            response = requests.request("POST", self.settings["order_urls"][0] + "/purchase/1",
                                        headers={"Idempotency-Key": key}, timeout=15)
        self.assertEqual(503, response.status_code)
        self.assertEqual("outcome_unknown", response.json()["error"]["code"])
        self.probe.call("GET", self.frontends[1], "/info/1", expected=503)
        self.assertEqual(63, self.probe.books(1)["quantity"])
        self.assertEqual(200, self.patch(key, {"quantity_delta": -1}, 1).status_code)
        duplicate = post(self.settings["order_urls"][1] + "/purchase/1",
                         headers={"Idempotency-Key": key}, timeout=10)
        self.assertEqual(503, duplicate.status_code)
        for url in self.settings["order_urls"]:
            self.assertEqual("unknown", self.probe.call("GET", url, "/attempts/" + key)["status"])
        self.assertEqual(63, self.probe.call("GET", self.frontends[1], "/info/1")["quantity"])


class BootstrapTests(unittest.TestCase):
    def test_migration_preserves_existing_rows_and_refuses_divergence(self):
        with tempfile.TemporaryDirectory() as temp:
            primary, mirror = (Path(temp) / name for name in ("original.db", "replica.db"))
            store = CatalogStore(primary, None, None)
            store.initialize([(1, "Original", "topic"), (42, "Custom", "topic")])
            with closing(sqlite3.connect(primary)) as db, db:
                db.execute("UPDATE books SET quantity=2, price_cents=123 WHERE id=1")
            store = CatalogStore(mirror, primary, mirror)
            store.initialize([(1, "Replacement", "x"), (5, "New", "topic")])
            with closing(sqlite3.connect(mirror)) as db, db:
                self.assertEqual(("Original", 2, 123), db.execute(
                    "SELECT title,quantity,price_cents FROM books WHERE id=1").fetchone())
                self.assertEqual(3, db.execute("SELECT COUNT(*) FROM books").fetchone()[0])
                db.execute("UPDATE books SET quantity=0 WHERE id=1")
            with self.assertRaises(ConsistencyError):
                store.initialize([])
            with closing(sqlite3.connect(mirror)) as db:
                self.assertEqual(0, db.execute("SELECT quantity FROM books WHERE id=1").fetchone()[0])
