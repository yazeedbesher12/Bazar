"""Real process/HTTP checks for Catalog databases with separate ownership."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import requests

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Pair:
    def __init__(self, both_primary=False):
        self.temporary = tempfile.TemporaryDirectory(prefix="catalog-rest-")
        self.directory = Path(self.temporary.name)
        self.urls = {s: f"http://127.0.0.1:{free_port()}" for s in ("primary", "secondary", "frontend")}
        self.token = uuid4().hex + uuid4().hex
        self.processes = {}
        self.logs = {}
        self.fault = None
        pair = self

        class Proxy(BaseHTTPRequestHandler):
            def do_GET(self):
                self.dispatch()

            def do_POST(self):
                self.dispatch()

            def log_message(self, *args):
                pass

            def dispatch(self):
                path = self.path
                fault = pair.fault
                matches = fault is not None and path.endswith(fault[0])
                if matches and fault[1] == "before":
                    self.send_error(503)
                    return
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                try:
                    r = requests.request(self.command, pair.urls["secondary"] + path, data=body,
                                         headers={k: v for k, v in self.headers.items() if k.lower() != "host"},
                                         timeout=8)
                except requests.RequestException:
                    self.send_error(503)
                    return
                if matches and fault[1] == "after":
                    # Peer persisted the request, but coordinator never receives its acknowledgement.
                    self.close_connection = True
                    return
                self.send_response(r.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(r.content)))
                self.end_headers()
                self.wfile.write(r.content)

        self.proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        self.proxy_url = f"http://127.0.0.1:{self.proxy.server_port}"
        self.thread = Thread(target=self.proxy.serve_forever, daemon=True)
        self.thread.start()
        self.envs = {}
        for node in ("frontend", "primary", "secondary"):
            env = dict(os.environ)
            for key in list(env):
                if key.startswith("CATALOG_"):
                    del env[key]
            if node == "frontend":
                env.update(CATALOG_URLS=self.urls["primary"] + "," + self.urls["secondary"],
                           ORDER_URLS="http://127.0.0.1:1", CACHE_ENABLED="true")
            else:
                env.update(CATALOG_DB_PATH=str(self.directory / (node + ".sqlite3")),
                           CATALOG_REPLICA_ROLE=node, CATALOG_REPLICA_ID=node,
                           CATALOG_PEER_ID="secondary" if node == "primary" else "primary",
                           CATALOG_SELF_URL=self.urls["primary"] if node == "primary" else self.proxy_url,
                           CATALOG_PEER_URL=self.proxy_url if node == "primary" else self.urls["primary"],
                           CATALOG_FRONTEND_URLS=self.urls["frontend"], CATALOG_REPLICATION_EPOCH="test-1",
                           CATALOG_REPLICATION_TOKEN=self.token)
            if both_primary and node == "secondary":
                env["CATALOG_REPLICA_ROLE"] = "primary"
            self.envs[node] = env
        try:
            for node in ("frontend", "primary", "secondary"):
                self.start(node)
        except BaseException:
            self.close()
            raise

    def start(self, node):
        log = open(self.directory / (node + ".log"), "ab")
        self.logs[node] = log
        self.processes[node] = subprocess.Popen(
            [sys.executable, "-m", "tests.test_catalog_rest_replication", "--worker", node,
             self.urls[node].rsplit(":", 1)[1]], cwd=ROOT, env=self.envs[node], stdout=log, stderr=subprocess.STDOUT)
        for _ in range(60):
            if self.processes[node].poll() is not None:
                raise RuntimeError((self.directory / (node + ".log")).read_text())
            try:
                if requests.get(self.urls[node] + "/health", timeout=.2).status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(.05)
        raise RuntimeError("Process readiness timed out")

    def stop(self, node):
        self.processes[node].terminate()
        self.processes[node].wait(timeout=10)
        self.logs[node].close()

    def close(self):
        for node, proc in self.processes.items():
            if proc.poll() is None:
                self.stop(node)
        self.proxy.shutdown()
        self.proxy.server_close()
        self.thread.join(5)
        self.temporary.cleanup()

    def call(self, node, method, path, status=200, payload=None, key=None, internal=False):
        headers = {}
        if key:
            headers["Idempotency-Key"] = key
        if internal:
            headers["X-Catalog-Token"] = self.token
        response = requests.request(method, self.urls[node] + path, json=payload,
                                    headers=headers, timeout=15)
        if response.status_code != status:
            raise AssertionError((node, method, path, status, response.status_code, response.text))
        return response.json()

    def patch(self, payload, node="primary", key=None, status=200, book=1):
        key = key or uuid4().hex
        return self.call(node, "PATCH", f"/update/{book}", status, payload, key)

    def inspect(self, key, node="primary"):
        return self.call(node, "GET", "/internal/catalog/operations/" + key, internal=True)

    def recover(self, key):
        return self.call("primary", "POST", "/internal/catalog/operations/" + key + "/recover", internal=True)

    def book(self):
        values = [self.call(n, "GET", "/info/1") for n in ("primary", "secondary", "frontend")]
        assert values[0] == values[1] == values[2], values
        return values[0]

    def blocked(self):
        for node in ("primary", "secondary", "frontend"):
            response = self.call(node, "GET", "/info/1", status=503)
            assert response["error"]["code"] == "consistency_unavailable"

    def raw(self, node):
        with closing(sqlite3.connect(self.directory / (node + ".sqlite3"))) as db:
            return db.execute("SELECT quantity,price_cents,version FROM books WHERE id=1").fetchone()


class CatalogRestProcessTests(unittest.TestCase):
    def setUp(self):
        self.pair = Pair()
        self.addCleanup(self.pair.close)

    def test_seven_books_independent_persistence_and_additive_restart(self):
        p = self.pair
        for node in ("primary", "secondary"):
            for book in range(1, 8):
                self.assertEqual(book, p.call(node, "GET", f"/info/{book}")["id"])
            rows = p.call(node, "GET", "/search/computer%20science")
            self.assertEqual([5, 6], [r["id"] for r in rows])
        self.assertNotEqual((p.directory / "primary.sqlite3").stat().st_ino,
                            (p.directory / "secondary.sqlite3").stat().st_ino)
        p.patch({"price": 18.25, "quantity_delta": 3}, node="secondary")
        for node in ("primary", "secondary"):
            p.stop(node)
            p.start(node)
        self.assertEqual((13, 1825, 1), p.raw("primary"))
        self.assertEqual(p.raw("primary"), p.raw("secondary"))
        self.assertEqual(13, p.book()["quantity"])

    def test_price_restock_decrement_and_combined_rejection(self):
        p = self.pair
        p.patch({"price": 3.25})
        p.patch({"quantity_delta": 5}, node="secondary")
        p.patch({"quantity_delta": -1})
        self.assertEqual((14, 325, 3), p.raw("primary"))
        key = uuid4().hex
        p.patch({"quantity_delta": -15, "price": 1}, key=key, status=409)
        p.patch({"price": 1, "quantity_delta": -15}, node="secondary", key=key, status=409)
        self.assertEqual((14, 325, 3), p.raw("secondary"))
        self.assertEqual("done", p.inspect(key)["state"])

    def test_replay_fingerprint_and_conflicting_ids(self):
        p = self.pair
        key = uuid4().hex
        first = p.patch({"quantity_delta": -1, "price": 12.5}, key=key)
        self.assertEqual(first, p.patch({"price": 12.50, "quantity_delta": -1}, key=key, node="secondary"))
        p.patch({"quantity_delta": -2}, key=key, status=409)
        p.patch({"quantity_delta": -1}, key=key, book=2, status=409)
        self.assertEqual(9, p.book()["quantity"])
        self.assertEqual(p.inspect(key)["envelope"], p.inspect(key, "secondary")["envelope"])

    def test_concurrent_writes_and_no_negative_inventory(self):
        p = self.pair
        p.patch({"quantity_delta": -7})
        def buy(i):
            return requests.patch(p.urls["primary" if i % 2 == 0 else "secondary"] + "/update/1",
                                  json={"quantity_delta": -1}, timeout=15).status_code
        with ThreadPoolExecutor(6) as pool:
            statuses = list(pool.map(buy, range(12)))
        self.assertTrue(all(s in (200, 409, 503) for s in statuses), statuses)
        self.assertLessEqual(statuses.count(200), 3)
        self.assertEqual(3 - statuses.count(200), p.book()["quantity"])
        while p.book()["quantity"]:
            p.patch({"quantity_delta": -1})
        p.patch({"quantity_delta": -1}, status=409)
        self.assertEqual(0, p.book()["quantity"])

    def test_peer_unavailable_before_prepare_changes_nothing(self):
        p = self.pair
        p.stop("secondary")
        key = uuid4().hex
        p.patch({"quantity_delta": -1}, key=key, status=503)
        self.assertEqual((10, 1000, 0), p.raw("primary"))
        p.call("primary", "GET", "/internal/catalog/operations/" + key, status=404, internal=True)
        p.start("secondary")
        self.assertEqual(10, p.book()["quantity"])

    def test_lost_prepare_ack_blocks_and_explicit_recovery_survives_restart(self):
        p = self.pair
        key = uuid4().hex
        p.fault = ("/prepare", "after")
        p.patch({"quantity_delta": -1}, key=key, status=503)
        self.assertEqual("prepared", p.inspect(key)["state"])
        self.assertEqual("prepared", p.inspect(key, "secondary")["state"])
        self.assertEqual((10, 1000, 0), p.raw("primary"))
        p.blocked()
        p.stop("primary")
        p.start("primary")
        p.fault = None
        p.patch({"quantity_delta": -1}, key=key, status=503)
        p.recover(key)
        self.assertEqual(9, p.book()["quantity"])
        p.recover(key)
        self.assertEqual(9, p.book()["quantity"])

    def test_failure_after_durable_primary_commit_rolls_forward(self):
        p = self.pair
        key = uuid4().hex
        p.fault = ("/committed", "before")
        p.patch({"quantity_delta": -1}, key=key, status=503)
        self.assertEqual("committed", p.inspect(key)["state"])
        self.assertEqual("prepared", p.inspect(key, "secondary")["state"])
        p.blocked()
        p.stop("primary")
        p.start("primary")
        p.fault = None
        p.recover(key)
        self.assertEqual((9, 1000, 1), p.raw("primary"))
        self.assertEqual(9, p.book()["quantity"])

    def test_partial_apply_never_unblocks_before_recovery(self):
        p = self.pair
        key = uuid4().hex
        p.fault = ("/applied", "before")
        p.patch({"price": 4, "quantity_delta": -1}, key=key, status=503)
        self.assertEqual((9, 400, 1), p.raw("primary"))
        self.assertEqual((10, 1000, 0), p.raw("secondary"))
        p.blocked()
        p.patch({"price": 2}, status=503)
        p.fault = None
        p.recover(key)
        self.assertEqual(9, p.book()["quantity"])

    def test_lost_apply_ack_does_not_duplicate_decrement(self):
        p = self.pair
        key = uuid4().hex
        p.fault = ("/applied", "after")
        p.patch({"quantity_delta": -1}, key=key, status=503)
        self.assertEqual((9, 1000, 1), p.raw("secondary"))
        p.blocked()
        p.fault = None
        p.recover(key)
        self.assertEqual(9, p.book()["quantity"])

    def test_cache_begin_precedes_prepare_and_stock_write(self):
        p = self.pair
        p.book()  # Warm the actual Frontend cache.
        key = uuid4().hex
        p.fault = ("/prepare", "before")
        p.patch({"price": 2}, key=key, status=503)
        p.call("frontend", "GET", "/info/1", status=503)
        self.assertEqual((10, 1000, 0), p.raw("primary"))
        self.assertEqual((10, 1000, 0), p.raw("secondary"))
        p.fault = None
        p.recover(key)
        self.assertEqual(2, p.book()["price"])

    def test_internal_auth_and_phase_validation(self):
        p = self.pair
        p.call("primary", "GET", "/internal/catalog/snapshot", status=403)
        key = uuid4().hex
        p.call("secondary", "POST", "/internal/catalog/operations/" + key + "/applied",
               status=409, internal=True)
        p.call("primary", "POST", "/internal/catalog/coordinate", payload={"bad": True},
               status=400, internal=True)
        p.call("primary", "POST", "/internal/catalog/prepare", payload={}, status=409, internal=True)

    def test_two_primaries_refuse_writes(self):
        p = self.pair
        p.stop("secondary")
        # Existing durable membership rejects role changes on restart.
        p.envs["secondary"]["CATALOG_REPLICA_ROLE"] = "primary"
        log = open(p.directory / "invalid-role.log", "wb")
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "tests.test_catalog_rest_replication", "--worker", "secondary",
                 p.urls["secondary"].rsplit(":", 1)[1]], cwd=ROOT, env=p.envs["secondary"],
                stdout=log, stderr=subprocess.STDOUT)
            self.assertNotEqual(0, proc.wait(timeout=10))
        finally:
            log.close()
        p.patch({"quantity_delta": -1}, status=503)
        self.assertEqual((10, 1000, 0), p.raw("primary"))

    def test_fresh_two_primary_configuration_cannot_write(self):
        other = Pair(both_primary=True)
        try:
            for node in ("primary", "secondary"):
                other.patch({"quantity_delta": -1}, node=node, status=503)
                self.assertEqual((10, 1000, 0), other.raw(node))
        finally:
            other.close()

    def test_frontend_begin_failure_prevents_any_catalog_journal(self):
        p = self.pair
        p.stop("frontend")
        key = uuid4().hex
        p.patch({"quantity_delta": -1}, key=key, status=503)
        for node in ("primary", "secondary"):
            self.assertEqual((10, 1000, 0), p.raw(node))
            p.call(node, "GET", "/internal/catalog/operations/" + key, status=404, internal=True)

    def test_terminal_frontend_id_cannot_authorize_new_mutation(self):
        p = self.pair
        key = uuid4().hex
        p.call("frontend", "POST", "/cache/updates/1/begin", payload={"operation_id": key})
        p.call("frontend", "POST", "/cache/updates/1/complete",
               payload={"operation_id": key, "outcome": "synchronized"})
        p.patch({"quantity_delta": -1}, key=key, status=503)
        self.assertEqual((10, 1000, 0), p.raw("primary"))

    def test_secondary_database_failure_after_commit_is_inspectable(self):
        p = self.pair
        key = uuid4().hex
        with closing(sqlite3.connect(p.directory / "secondary.sqlite3")) as db, db:
            db.execute("CREATE TRIGGER inject BEFORE UPDATE ON books BEGIN SELECT RAISE(ABORT,'injected'); END")
        p.patch({"quantity_delta": -1}, key=key, status=503)
        self.assertEqual("applied", p.inspect(key)["state"])
        self.assertEqual("committed", p.inspect(key, "secondary")["state"])
        p.blocked()
        with closing(sqlite3.connect(p.directory / "secondary.sqlite3")) as db, db:
            db.execute("DROP TRIGGER inject")
        p.recover(key)
        self.assertEqual(9, p.book()["quantity"])


    def test_legacy_receipt_cannot_be_executed_again(self):
        p = self.pair
        key = uuid4().hex
        with closing(sqlite3.connect(p.directory / "primary.sqlite3")) as db, db:
            db.execute("INSERT INTO operations VALUES (?,?,?,?,?,?)",
                       (key, 1, -1, None, json.dumps({"id": 1}), 200))
        p.patch({"quantity_delta": -1}, key=key, node="secondary", status=503)
        p.patch({"quantity_delta": -2}, key=key, status=409)
        self.assertEqual((10, 1000, 0), p.raw("primary"))
        self.assertEqual(10, p.book()["quantity"])



def worker(node, port):
    from werkzeug.serving import make_server
    from tests.test_bazar import load_module
    kind = "frontend" if node == "frontend" else "catalog"
    module = load_module("catalog_process", kind + "/app.py")
    make_server("127.0.0.1", int(port), module.app, threaded=True).serve_forever()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        worker(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
