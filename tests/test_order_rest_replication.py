"""Five real host processes with four independently owned backend databases."""

import json
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import requests

from tests.test_catalog_rest_replication import Pair, ROOT, free_port


class OrderPair:
    def __init__(self):
        self.catalog = Pair()
        self.directory = self.catalog.directory
        self.urls = {n: f"http://127.0.0.1:{free_port()}" for n in ("order1", "order2")}
        self.token = uuid4().hex + uuid4().hex
        self.fault = None
        self.drop_catalog_response = False
        self.dispatch_count = 0
        self.processes = {}
        self.logs = {}
        self.envs = {}
        pair = self

        class Proxy(BaseHTTPRequestHandler):
            def do_GET(self):
                self.dispatch()

            def do_POST(self):
                self.dispatch()

            def do_PATCH(self):
                self.dispatch()

            def log_message(self, *args):
                pass

            def dispatch(self):
                catalog = self.server is pair.catalog_proxy
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                event = json.loads(body) if body and not catalog else {}
                phase = event.get("phase")
                fault = pair.fault
                matched = not catalog and self.path == "/internal/order/events" and fault and phase == fault[0]
                if matched and fault[1] in ("before", "conflict"):
                    self.send_error(409 if fault[1] == "conflict" else 503)
                    return
                if catalog and self.command == "PATCH":
                    pair.dispatch_count += 1
                target = pair.catalog.urls["primary"] if catalog else pair.urls["order2"]
                try:
                    r = requests.request(self.command, target + self.path, data=body,
                                         headers={k: v for k, v in self.headers.items() if k.lower() != "host"},
                                         timeout=15)
                except requests.RequestException:
                    self.send_error(503)
                    return
                if ((matched and fault[1] == "after") or
                        (catalog and self.command == "PATCH" and pair.drop_catalog_response)):
                    self.close_connection = True
                    return
                self.send_response(r.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(r.content)))
                self.end_headers()
                self.wfile.write(r.content)

        self.order_proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        self.catalog_proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        self.order_proxy_url = f"http://127.0.0.1:{self.order_proxy.server_port}"
        self.catalog_proxy_url = f"http://127.0.0.1:{self.catalog_proxy.server_port}"
        self.threads = []
        for server in (self.order_proxy, self.catalog_proxy):
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.threads.append(thread)
        for node in ("order1", "order2"):
            env = dict(os.environ)
            for key in list(env):
                if key.startswith(("ORDER_", "CATALOG_")):
                    del env[key]
            env.update(ORDER_DB_PATH=str(self.directory / (node + ".sqlite3")),
                       ORDER_REPLICA_ROLE="primary" if node == "order1" else "secondary",
                       ORDER_REPLICA_ID=node, ORDER_PEER_ID="order2" if node == "order1" else "order1",
                       ORDER_SELF_URL=self.urls[node] if node == "order1" else self.order_proxy_url,
                       ORDER_PEER_URL=self.order_proxy_url if node == "order1" else self.urls["order1"],
                       ORDER_REPLICATION_EPOCH="test-order-1", ORDER_REPLICATION_TOKEN=self.token,
                       ORDER_CATALOG_PRIMARY_URL=self.catalog.urls["primary"],
                       ORDER_CATALOG_REPLICATION_TOKEN=self.catalog.token, CATALOG_URL=self.catalog_proxy_url)
            self.envs[node] = env
        try:
            for node in self.urls:
                self.start(node)
            self.catalog.stop("frontend")
            self.catalog.envs["frontend"]["ORDER_URLS"] = ",".join(self.urls.values())
            self.catalog.start("frontend")
        except BaseException:
            self.close()
            raise

    def start(self, node):
        log = open(self.directory / (node + ".log"), "ab")
        self.logs[node] = log
        proc = subprocess.Popen([sys.executable, "-m", "tests.test_order_rest_replication", "--worker",
                                 self.urls[node].rsplit(":", 1)[1]], cwd=ROOT, env=self.envs[node],
                                stdout=log, stderr=subprocess.STDOUT)
        self.processes[node] = proc
        for _ in range(60):
            if proc.poll() is not None:
                raise RuntimeError((self.directory / (node + ".log")).read_text())
            try:
                if requests.get(self.urls[node] + "/health", timeout=.2).status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(.05)
        raise RuntimeError("Order readiness timeout")

    def stop(self, node):
        self.processes[node].terminate()
        self.processes[node].wait(timeout=10)
        self.logs[node].close()

    def close(self):
        for node, proc in self.processes.items():
            if proc.poll() is None:
                self.stop(node)
        for log in self.logs.values():
            log.close()
        for server in (self.order_proxy, self.catalog_proxy):
            server.shutdown()
            server.server_close()
        for thread in self.threads:
            thread.join(5)
        self.catalog.close()

    def call(self, node, method, path, status=200, payload=None, key=None, internal=False):
        headers = {"X-Order-Token": self.token} if internal else {}
        if key:
            headers["Idempotency-Key"] = key
        url = self.catalog.urls["frontend"] if node == "frontend" else self.urls[node]
        r = requests.request(method, url + path, json=payload, headers=headers, timeout=25)
        if r.status_code != status:
            raise AssertionError((node, method, path, status, r.status_code, r.text))
        return r.json()

    def buy(self, key=None, node="order1", status=201, book=1):
        return self.call(node, "POST", f"/purchase/{book}", status, key=key or uuid4().hex)

    def inspect(self, key, node="order1"):
        return self.call(node, "GET", "/internal/order/attempts/" + key, internal=True)

    def recover(self, key):
        return self.call("order1", "POST", "/internal/order/attempts/" + key + "/recover", internal=True)

    def equal(self, key):
        rows = [self.call(n, "GET", "/attempts/" + key) for n in self.urls]
        assert rows[0] == rows[1], rows
        return rows[0]


class OrderRestProcessTests(unittest.TestCase):
    def setUp(self):
        self.p = OrderPair()
        self.addCleanup(self.p.close)

    def test_independent_files_success_both_endpoints_and_attempt_agreement(self):
        p = self.p
        first, second = p.buy(), p.buy(node="order2")
        for receipt in (first, second):
            self.assertEqual(receipt, p.equal(receipt["attempt_id"]))
        self.assertEqual(8, p.catalog.book()["quantity"])
        files = [p.directory / (name + ".sqlite3") for name in ("primary", "secondary", "order1", "order2")]
        self.assertEqual(4, len({f.stat().st_ino for f in files}))
        self.assertEqual(2, p.dispatch_count)

    def test_frontend_round_robin_purchase_and_cache_freshness(self):
        p = self.p
        p.catalog.book()
        keys = [uuid4().hex for _ in range(4)]
        for key in keys:
            receipt = p.buy(key, node="frontend")
            self.assertEqual(receipt, p.equal(key))
        log = (p.directory / "frontend.log").read_text()
        selected = [line for line in log.splitlines() if "operation=purchase selected_replica=" in line]
        self.assertEqual(4, len(selected))
        for i, line in enumerate(selected):
            self.assertIn(list(p.urls.values())[i % 2], line)
            ingress = (p.directory / (("order1" if i % 2 == 0 else "order2") + ".log")).read_text()
            self.assertIn(keys[i], ingress)
        self.assertEqual(6, p.catalog.book()["quantity"])

    def test_duplicate_key_cross_replica_and_conflict(self):
        p = self.p
        key = uuid4().hex
        receipt = p.buy(key)
        self.assertEqual(receipt, p.buy(key, node="order2"))
        p.buy(key, node="order2", book=2, status=409)
        self.assertEqual(1, p.dispatch_count)
        self.assertEqual(9, p.catalog.book()["quantity"])

    def test_concurrent_duplicates_and_no_overselling(self):
        p = self.p
        p.catalog.patch({"quantity_delta": -7})
        key = uuid4().hex
        def once(i):
            return requests.post(p.urls["order1" if i % 2 == 0 else "order2"] + "/purchase/1",
                                 headers={"Idempotency-Key": key}, timeout=25).status_code
        with ThreadPoolExecutor(4) as pool:
            statuses = list(pool.map(once, range(6)))
        self.assertIn(201, statuses)
        self.assertTrue(all(s in (201, 503) for s in statuses), statuses)
        self.assertEqual(1, p.dispatch_count)
        self.assertEqual(2, p.catalog.book()["quantity"])
        p.buy()
        p.buy(node="order2")
        p.buy(status=409)
        self.assertEqual(0, p.catalog.book()["quantity"])
        self.assertEqual(4, p.dispatch_count)

    def test_secondary_unavailable_before_reservation(self):
        p = self.p
        p.stop("order2")
        key = uuid4().hex
        p.buy(key, status=503)
        self.assertEqual(0, p.dispatch_count)
        self.assertEqual(10, p.catalog.book()["quantity"])
        p.start("order2")
        p.call("order1", "GET", "/attempts/" + key, status=404)

    def test_primary_unavailable_secondary_does_not_dispatch(self):
        p = self.p
        p.stop("order1")
        p.buy(node="order2", status=503)
        self.assertEqual(0, p.dispatch_count)
        self.assertEqual(10, p.catalog.book()["quantity"])

    def test_lost_reserved_ack_never_dispatches_and_recovers_after_restart(self):
        p = self.p
        key = uuid4().hex
        p.fault = ("reserved", "after")
        p.buy(key, status=503)
        self.assertEqual(0, p.dispatch_count)
        self.assertEqual("reserved", p.inspect(key)["event"]["phase"])
        self.assertEqual("reserved", p.inspect(key, "order2")["event"]["phase"])
        p.stop("order1")
        p.start("order1")
        p.fault = None
        outcome = p.recover(key)
        self.assertEqual(503, outcome["status"])
        self.assertEqual("failed", p.equal(key)["status"])
        self.assertEqual(0, p.dispatch_count)
        p.buy(key, status=503)

    def test_crash_window_after_dispatch_intent_does_not_retry_patch(self):
        p = self.p
        key = uuid4().hex
        p.fault = ("dispatch", "after")
        p.buy(key, status=503)
        self.assertEqual(0, p.dispatch_count)
        p.stop("order1")
        p.start("order1")
        p.fault = None
        p.recover(key)
        self.assertEqual("unknown", p.equal(key)["status"])
        p.recover(key)
        p.buy(key, node="order2", status=503)
        self.assertEqual(0, p.dispatch_count)

    def test_lost_catalog_response_reconciles_from_durable_catalog_status(self):
        p = self.p
        key = uuid4().hex
        p.drop_catalog_response = True
        p.buy(key, status=503)
        self.assertEqual("unknown", p.equal(key)["status"])
        self.assertEqual(1, p.dispatch_count)
        self.assertEqual(9, p.catalog.book()["quantity"])
        p.drop_catalog_response = False
        recovered = p.recover(key)
        self.assertEqual(201, recovered["status"])
        self.assertEqual(recovered["body"], p.equal(key))
        self.assertEqual(recovered["body"], p.buy(key, node="order2"))
        self.assertEqual(1, p.dispatch_count)

    def test_partial_finalization_cannot_return_false_completed_receipt(self):
        p = self.p
        key = uuid4().hex
        p.fault = ("outcome", "before")
        p.buy(key, status=503)
        self.assertEqual("completed", p.inspect(key)["record"]["status"])
        self.assertEqual("pending", p.inspect(key, "order2")["record"]["status"])
        for node in p.urls:
            p.call(node, "GET", "/attempts/" + key, status=503)
        self.assertEqual(1, p.dispatch_count)
        p.stop("order1")
        p.start("order1")
        p.fault = None
        outcome = p.recover(key)
        self.assertEqual(201, outcome["status"])
        self.assertEqual(outcome["body"], p.equal(key))
        self.assertEqual(1, p.dispatch_count)

    def test_lost_outcome_ack_can_replay_completed_without_decrement(self):
        p = self.p
        key = uuid4().hex
        p.fault = ("outcome", "after")
        p.buy(key, status=503)
        p.fault = None
        self.assertEqual("completed", p.equal(key)["status"])
        p.buy(key, node="order2")
        self.assertEqual(1, p.dispatch_count)

    def test_authentication_duplicate_and_reordered_events(self):
        p = self.p
        p.call("order1", "GET", "/internal/order/snapshot", status=403)
        receipt = p.buy()
        events = p.call("order1", "GET", "/internal/order/snapshot", internal=True)["events"]
        for event in reversed(events):
            self.assertEqual(event, p.call("order2", "POST", "/internal/order/events",
                                          payload=event, internal=True))
        altered = dict(events[0], version=99)
        p.call("order2", "POST", "/internal/order/events", payload=altered, status=409, internal=True)
        p.call("order2", "POST", "/internal/order/events", payload={}, status=400, internal=True)
        self.assertEqual(receipt, p.equal(receipt["attempt_id"]))
        self.assertEqual(1, p.dispatch_count)

    def test_missing_book_and_failed_attempt_replay(self):
        p = self.p
        p.buy(book=999, status=404)
        self.assertEqual(0, p.dispatch_count)
        p.catalog.patch({"quantity_delta": -10})
        key = uuid4().hex
        p.buy(key, status=409)
        self.assertEqual("failed", p.equal(key)["status"])
        p.buy(key, node="order2", status=409)
        self.assertEqual(1, p.dispatch_count)

    def test_concurrent_distinct_attempts_have_one_decrement_per_receipt(self):
        p = self.p
        p.catalog.patch({"quantity_delta": -7})
        keys = [uuid4().hex for _ in range(8)]
        def once(i):
            r = requests.post(p.urls["order1" if i % 2 == 0 else "order2"] + "/purchase/1",
                              headers={"Idempotency-Key": keys[i]}, timeout=25)
            return r.status_code, r.json()
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(once, range(8)))
        succeeded = [body for status, body in results if status == 201]
        self.assertTrue(succeeded)
        self.assertTrue(all(status in (201, 409, 503) for status, _ in results), results)
        self.assertLessEqual(len(succeeded), 3)
        self.assertEqual(3 - len(succeeded), p.catalog.book()["quantity"])
        for receipt in succeeded:
            self.assertEqual(receipt, p.equal(receipt["attempt_id"]))

    def test_catalog_partial_apply_then_order_reconciliation(self):
        p = self.p
        key = uuid4().hex
        p.catalog.fault = ("/applied", "before")
        p.buy(key, status=503)
        self.assertEqual("unknown", p.equal(key)["status"])
        p.catalog.blocked()
        self.assertEqual(503, p.recover(key)["status"])
        self.assertEqual(1, p.dispatch_count)
        p.catalog.fault = None
        p.catalog.recover(key)
        self.assertEqual(201, p.recover(key)["status"])
        self.assertEqual("completed", p.equal(key)["status"])
        self.assertEqual(9, p.catalog.book()["quantity"])
        self.assertEqual(1, p.dispatch_count)


    def test_post_dispatch_replication_conflict_remains_unknown_to_client(self):
        p = self.p
        key = uuid4().hex
        p.fault = ("outcome", "conflict")
        error = p.buy(key, status=503)
        self.assertEqual("outcome_unknown", error["error"]["code"])
        self.assertEqual(1, p.dispatch_count)
        for node in p.urls:
            p.call(node, "GET", "/attempts/" + key, status=503)
        p.fault = None
        self.assertEqual(201, p.recover(key)["status"])
        self.assertEqual(1, p.dispatch_count)



def worker(port):
    from werkzeug.serving import make_server
    from tests.test_bazar import load_module
    module = load_module("order_process", "order/app.py")
    make_server("127.0.0.1", int(port), module.app, threaded=True).serve_forever()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        unittest.main()
