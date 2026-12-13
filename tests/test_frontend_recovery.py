"""Recovery admission with real HTTP, processes and independent Catalog files."""

import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import requests

from tests.test_catalog_rest_replication import Pair
from tests.test_order_rest_replication import OrderPair


class RecoveryPair:
    def __init__(self, disabled=False, orders=False):
        self.orders = OrderPair() if orders else None
        self.pair = self.orders.catalog if self.orders else Pair()
        p = self.pair
        self.token = uuid4().hex + uuid4().hex
        self.drop = None
        fixture = self

        class Proxy(BaseHTTPRequestHandler):
            def do_GET(self):
                self.dispatch()

            def do_POST(self):
                self.dispatch()

            def log_message(self, *args):
                pass

            def dispatch(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                try:
                    r = requests.request(self.command, p.urls["frontend"] + self.path, data=body,
                                         headers={k: v for k, v in self.headers.items() if k.lower() != "host"},
                                         timeout=10)
                except requests.RequestException:
                    self.send_error(503)
                    return
                if fixture.drop and self.path.endswith("/" + fixture.drop):
                    self.close_connection = True
                    return
                self.send_response(r.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(r.content)))
                self.end_headers()
                self.wfile.write(r.content)

        self.proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        self.url = f"http://127.0.0.1:{self.proxy.server_port}"
        self.thread = Thread(target=self.proxy.serve_forever, daemon=True)
        self.thread.start()
        try:
            p.stop("primary")
            p.envs["primary"].update(FRONTEND_RECOVERY_TOKEN=self.token, CATALOG_FRONTEND_URLS=self.url)
            p.start("primary")
            p.stop("frontend")
            p.envs["frontend"].update(
                FRONTEND_RECOVERY_ENABLED="true", FRONTEND_SELF_URL=self.url,
                FRONTEND_CATALOG_PRIMARY_URL=p.urls["primary"],
                FRONTEND_CATALOG_REPLICATION_TOKEN=p.token,
                FRONTEND_RECOVERY_TOKEN=self.token,
                FRONTEND_RECOVERY_DB_PATH=str(p.directory / "frontend-invalidations.sqlite3"),
                CACHE_ENABLED="false" if disabled else "true")
            p.start("frontend")
        except BaseException:
            self.close()
            raise

    def close(self):
        self.proxy.shutdown()
        self.proxy.server_close()
        self.thread.join(5)
        if self.orders:
            self.orders.close()
        else:
            self.pair.close()

    def front(self, method, path, status=200, payload=None):
        r = requests.request(method, self.pair.urls["frontend"] + path, json=payload,
                             headers={"X-Frontend-Token": self.token}, timeout=40)
        if r.status_code != status:
            raise AssertionError((method, path, status, r.status_code, r.text))
        return r.json()

    def state(self):
        return self.front("GET", "/internal/frontend/recovery/state")

    def identity(self):
        return {key: self.state()[key] for key in ("frontend_url", "incarnation", "ledger_id", "ticket")}

    def register(self, status=200):
        return self.front("POST", "/internal/frontend/recovery/register", status)

    def restart(self):
        self.pair.stop("frontend")
        self.pair.start("frontend")

    def resolve(self, operation):
        return self.pair.call("primary", "POST", "/internal/catalog/frontends/resolve-orphan",
                              payload=dict(self.identity(), operation_id=operation), internal=True)


class FrontendRecoveryTests(unittest.TestCase):
    def fixture(self, **kwargs):
        p = RecoveryPair(**kwargs)
        self.addCleanup(p.close)
        return p

    def test_clean_restart_starts_closed_and_repeated_registration_is_idempotent(self):
        f = self.fixture()
        f.front("GET", "/health")
        f.front("GET", "/ready", 503)
        f.front("GET", "/info/1", 503)
        first = f.register()
        f.front("GET", "/ready")
        self.assertEqual(10, f.front("GET", "/info/1")["quantity"])
        self.assertEqual(first["incarnation"], f.register()["incarnation"])
        before = f.identity()
        f.restart()
        f.front("GET", "/info/1", 503)
        self.assertNotEqual(before["incarnation"], f.state()["incarnation"])
        self.assertEqual(before["ledger_id"], f.state()["ledger_id"])
        f.register()
        self.assertEqual(10, f.front("GET", "/info/1")["quantity"])

    def test_prepared_operation_restores_blocks_and_requires_explicit_recovery(self):
        f = self.fixture()
        f.register()
        op = uuid4().hex
        f.pair.fault = ("/prepare", "after")
        f.pair.patch({"quantity_delta": -1}, key=op, status=503)
        f.restart()
        f.register(503)
        self.assertEqual("prepared", f.pair.inspect(op)["state"])
        f.front("GET", "/info/1", 503)
        self.assertTrue(any(r["operation_id"] == op and r["status"] == "pending" for r in f.state()["operations"]))
        f.pair.fault = None
        f.pair.recover(op)
        f.register()
        self.assertEqual(9, f.front("GET", "/info/1")["quantity"])

    def test_committed_operation_is_reconciled_without_repeating_delta(self):
        f = self.fixture()
        f.register()
        op = uuid4().hex
        f.pair.fault = ("/committed", "before")
        f.pair.patch({"quantity_delta": -1}, key=op, status=503)
        self.assertEqual("committed", f.pair.inspect(op)["state"])
        f.restart()
        f.front("GET", "/info/1", 503)
        f.pair.fault = None
        f.register()
        self.assertEqual("done", f.pair.inspect(op)["state"])
        self.assertEqual(9, f.front("GET", "/info/1")["quantity"])

    def test_partial_application_reconciles_both_replicas_before_activation(self):
        f = self.fixture()
        f.register()
        op = uuid4().hex
        f.pair.fault = ("/applied", "before")
        f.pair.patch({"quantity_delta": -1, "price": 4}, key=op, status=503)
        self.assertNotEqual(f.pair.raw("primary"), f.pair.raw("secondary"))
        f.restart()
        f.register(503)
        f.front("GET", "/info/1", 503)
        f.pair.fault = None
        f.register()
        self.assertEqual((9, 400, 1), f.pair.raw("primary"))
        self.assertEqual(f.pair.raw("primary"), f.pair.raw("secondary"))
        self.assertEqual(4, f.front("GET", "/info/1")["price"])

    def test_lost_begin_ack_survives_restart_without_journal_and_requires_manual_resolution(self):
        f = self.fixture()
        f.register()
        op = uuid4().hex
        f.drop = "begin"
        f.pair.patch({"quantity_delta": -1}, key=op, status=503)
        f.pair.call("primary", "GET", "/internal/catalog/operations/" + op, 404, internal=True)
        f.drop = None
        f.restart()
        f.register(503)
        f.front("GET", "/info/1", 503)
        self.assertEqual((10, 1000, 0), f.pair.raw("primary"))
        f.resolve(op)
        f.resolve(op)
        f.register()
        self.assertEqual(10, f.front("GET", "/info/1")["quantity"])

    def test_lost_complete_ack_restores_terminal_id_and_fresh_cache(self):
        f = self.fixture()
        f.register()
        f.front("GET", "/info/1")
        op = uuid4().hex
        f.drop = "complete"
        f.pair.patch({"quantity_delta": -1}, key=op, status=503)
        self.assertEqual("verified", f.pair.inspect(op)["state"])
        f.drop = None
        f.restart()
        f.register()
        self.assertEqual(9, f.front("GET", "/info/1")["quantity"])
        state = f.front("POST", "/cache/updates/1/begin", payload={"operation_id": op})
        self.assertEqual("synchronized", state["status"])
        self.assertFalse(state["lookups_blocked"])

    def test_unavailable_coordinator_and_secondary_keep_admission_closed(self):
        f = self.fixture()
        for node in ("primary", "secondary"):
            f.pair.stop(node)
            f.register(503)
            f.front("GET", "/info/1", 503)
            f.pair.start(node)
        f.register()
        f.front("GET", "/info/1")

    def test_previous_incarnation_and_previous_ticket_activation_are_rejected(self):
        f = self.fixture()
        f.register()
        old = f.identity()
        f.restart()
        f.front("POST", "/internal/frontend/recovery/activate", 409, old)
        f.front("GET", "/info/1", 503)
        f.pair.stop("secondary")
        f.register(503)
        ticket1 = f.identity()
        f.register(503)
        f.front("POST", "/internal/frontend/recovery/activate", 409, ticket1)
        f.pair.start("secondary")
        f.register()

    def test_disabled_cache_still_gates_and_restores_pending_invalidations(self):
        f = self.fixture(disabled=True)
        f.front("GET", "/info/1", 503)
        f.register()
        op = uuid4().hex
        f.front("POST", "/cache/updates/1/begin", payload={"operation_id": op})
        f.restart()
        f.register(503)
        f.resolve(op)
        f.register()
        f.front("GET", "/info/1")
        f.front("GET", "/info/1")
        log = (f.pair.directory / "frontend.log").read_text()
        self.assertNotIn("CACHE HIT", log)
        self.assertNotIn("CACHE MISS", log)

    def test_ledger_loss_cannot_silently_erase_old_invalidation_state(self):
        f = self.fixture()
        f.register()
        f.pair.stop("frontend")
        path = f.pair.directory / "frontend-invalidations.sqlite3"
        path.rename(f.pair.directory / "saved-invalidations.sqlite3")
        f.pair.start("frontend")
        f.register(503)
        f.front("GET", "/info/1", 503)

    def test_callbacks_remain_available_but_require_internal_authentication(self):
        f = self.fixture()
        r = requests.post(f.pair.urls["frontend"] + "/cache/updates/1/begin",
                          json={"operation_id": uuid4().hex}, timeout=5)
        self.assertEqual(403, r.status_code)
        op = uuid4().hex
        f.front("POST", "/cache/updates/1/begin", payload={"operation_id": op})
        f.front("POST", "/cache/updates/1/complete", payload={"operation_id": op, "outcome": "failed"})
        f.restart()
        self.assertEqual("failed", next(r for r in f.state()["operations"] if r["operation_id"] == op)["status"])
        f.front("GET", "/info/1", 503)

    def test_purchases_and_lookups_during_recovery_do_not_open_the_gate(self):
        f = self.fixture(orders=True)
        def lookups():
            for _ in range(8):
                f.front("GET", "/info/1", 503)
        with ThreadPoolExecutor(2) as pool:
            reading = pool.submit(lookups)
            receipt = f.orders.buy(node="frontend")
            reading.result(timeout=20)
        self.assertEqual("completed", receipt["status"])
        f.front("GET", "/info/1", 503)
        f.register()
        self.assertEqual(9, f.front("GET", "/info/1")["quantity"])

    def test_full_admission_option_blocks_all_business_routes(self):
        f = self.fixture(orders=True)
        f.pair.stop("frontend")
        f.pair.envs["frontend"]["FRONTEND_RECOVERY_PROTECT_ALL"] = "true"
        f.pair.start("frontend")
        f.front("GET", "/health")
        f.front("GET", "/search/computer%20science", 503)
        f.front("POST", "/purchase/1", 503)
        f.front("GET", "/info/1", 503)
        self.assertEqual((10, 1000, 0), f.pair.raw("primary"))
        f.register()
        f.front("GET", "/search/computer%20science")
        receipt = f.front("POST", "/purchase/1", 201)
        self.assertEqual("completed", receipt["status"])



class RecoveryGenerationTests(unittest.TestCase):
    def test_recovery_discards_pre_registration_inflight_lookup(self):
        from tests.test_frontend_lab2 import frontend
        module = frontend()
        cache = module.lookup_cache
        from frontend.recovery import Admission
        from unittest.mock import patch, Mock
        ledger = Mock(identity=uuid4().hex)
        with patch.dict(os.environ, {
                "FRONTEND_SELF_URL": "http://front", "FRONTEND_CATALOG_PRIMARY_URL": "http://primary",
                "FRONTEND_CATALOG_REPLICATION_TOKEN": "c" * 32, "FRONTEND_RECOVERY_TOKEN": "f" * 32}):
            admission = Admission(module.app, cache, ledger)
        cache.admission = admission
        admission.state = "ready"
        generation, _, _ = cache.start_lookup(1, True)
        admission.state = "blocked"
        with patch("requests.post", side_effect=requests.ConnectionError()):
            with self.assertRaises(requests.RequestException):
                admission.register()
        admission.state = "ready"
        self.assertFalse(cache.finish_lookup(1, generation, b"stale")[0])
        self.assertIsNone(cache.get(1))
