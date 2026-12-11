"""Deterministic tests of the Catalog-to-Frontend update protocol."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import mock

from tests.test_bazar import FakeResponse
from tests.test_frontend_lab2 import book, frontend, lookup_response


OP_A = "a" * 32
OP_B = "b" * 32


class ConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.module = frontend()

    def update(self, action="begin", operation_id=OP_A, book_id=1, outcome=None):
        payload = {"operation_id": operation_id}
        if outcome is not None:
            payload["outcome"] = outcome
        with self.module.app.test_client() as client:
            return client.post(f"/cache/updates/{book_id}/{action}", json=payload)

    def lookup(self, book_id=1):
        with self.module.app.test_client() as client:
            return client.get(f"/info/{book_id}")

    def assert_blocked(self, response):
        self.assertEqual(503, response.status_code)
        self.assertEqual("consistency_unavailable", response.get_json()["error"]["code"])
        self.assertEqual("1", response.headers["Retry-After"])

    def test_begin_evicts_cached_book_before_acknowledgement(self):
        with mock.patch("requests.request", side_effect=lookup_response) as http:
            self.assertEqual(200, self.lookup().status_code)
            response = self.update()
            self.assertEqual(200, response.status_code)
            self.assertEqual({"book_id": 1, "operation_id": OP_A, "status": "pending",
                              "pending_updates": 1, "lookups_blocked": True}, response.get_json())
            self.assertIsNone(self.module.lookup_cache.get(1))
            self.assert_blocked(self.lookup())
            self.assertEqual(1, http.call_count)

    def test_completion_fetches_new_state_then_caches_it(self):
        with mock.patch("requests.request", side_effect=[FakeResponse(200, book()),
                 FakeResponse(200, {**book(), "price": 20, "quantity": 6})]) as http:
            self.lookup()
            self.update()
            response = self.update("complete", outcome="synchronized")
            self.assertEqual(200, response.status_code)
            self.assertEqual({"book_id": 1, "operation_id": OP_A, "status": "synchronized",
                              "pending_updates": 0, "lookups_blocked": False}, response.get_json())
            for _ in range(2):
                result = self.lookup().get_json()
                self.assertEqual((20, 6), (result["price"], result["quantity"]))
            self.assertEqual(2, http.call_count)

    def test_failed_and_incomplete_updates_keep_lookups_blocked(self):
        self.update()
        with mock.patch("requests.request") as http:
            self.assert_blocked(self.lookup())
            response = self.update("complete", outcome="failed")
            self.assertEqual("failed", response.get_json()["status"])
            self.assertEqual(1, response.get_json()["pending_updates"])
            self.assert_blocked(self.lookup())
            http.assert_not_called()

    def test_failed_update_can_be_safely_rolled_back(self):
        self.update()
        self.update("complete", outcome="failed")
        response = self.update("complete", outcome="rolled_back")
        self.assertEqual(200, response.status_code)
        self.assertFalse(response.get_json()["lookups_blocked"])
        with mock.patch("requests.request", side_effect=lookup_response):
            self.assertEqual(book(), self.lookup().get_json())

    def test_failed_update_can_later_be_synchronized(self):
        self.update()
        self.update("complete", outcome="failed")
        self.assertEqual(200, self.update("complete", outcome="synchronized").status_code)
        with mock.patch("requests.request", side_effect=lookup_response):
            self.assertEqual(200, self.lookup().status_code)

    def test_multiple_operations_require_every_completion(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda op: self.update(operation_id=op), [OP_A, OP_B]))
        self.assertEqual([200, 200], [response.status_code for response in responses])
        self.assertEqual([1, 2], sorted(response.get_json()["pending_updates"] for response in responses))
        response = self.update("complete", outcome="synchronized")
        self.assertEqual(1, response.get_json()["pending_updates"])
        with mock.patch("requests.request") as http:
            self.assert_blocked(self.lookup())
            http.assert_not_called()
        self.assertFalse(self.update("complete", OP_B, outcome="rolled_back").get_json()["lookups_blocked"])
        with mock.patch("requests.request", side_effect=lookup_response):
            self.assertEqual(200, self.lookup().status_code)

    def test_concurrent_duplicate_begin_and_complete_are_idempotent(self):
        with ThreadPoolExecutor(max_workers=8) as executor:
            responses = list(executor.map(lambda _: self.update(), range(16)))
        self.assertTrue(all(response.status_code == 200 for response in responses))
        self.assertTrue(all(response.get_json()["pending_updates"] == 1 for response in responses))
        with ThreadPoolExecutor(max_workers=8) as executor:
            responses = list(executor.map(
                lambda _: self.update("complete", outcome="synchronized"), range(16)))
        self.assertTrue(all(response.status_code == 200 for response in responses))
        self.assertTrue(all(response.get_json()["pending_updates"] == 0 for response in responses))

    def test_late_duplicate_begin_does_not_reblock_or_evict_fresh_data(self):
        self.update()
        self.update("complete", outcome="synchronized")
        with mock.patch("requests.request", side_effect=lookup_response) as http:
            self.lookup()
            response = self.update()
            self.assertEqual("synchronized", response.get_json()["status"])
            self.assertFalse(response.get_json()["lookups_blocked"])
            self.lookup()
            http.assert_called_once()

    def test_old_completion_cannot_release_a_new_update(self):
        self.update()
        self.update("complete", outcome="synchronized")
        self.update(operation_id=OP_B)
        response = self.update("complete", outcome="synchronized")
        self.assertTrue(response.get_json()["lookups_blocked"])
        with mock.patch("requests.request") as http:
            self.assert_blocked(self.lookup())
            http.assert_not_called()

    def test_conflicting_operations_and_unknown_completion_do_not_unblock(self):
        self.assertEqual(404, self.update("complete", outcome="synchronized").status_code)
        self.update()
        self.assertEqual(409, self.update(book_id=2).status_code)
        self.assertEqual(409, self.update("complete", book_id=2, outcome="synchronized").status_code)
        self.update("complete", outcome="synchronized")
        response = self.update("complete", outcome="rolled_back")
        self.assertEqual(409, response.status_code)
        self.assertEqual("update_conflict", response.get_json()["error"]["code"])

    def test_other_books_search_and_purchases_keep_working(self):
        self.update()
        with mock.patch("requests.request", side_effect=lookup_response):
            self.assertEqual(200, self.lookup(2).status_code)
        with mock.patch("requests.request", return_value=FakeResponse(200, [])) as http, \
                self.module.app.test_client() as client:
            self.assertEqual(200, client.get("/search/topic").status_code)
            client.post("/purchase/1")
            self.assertEqual("POST", http.call_args.args[0])
            self.assertTrue(http.call_args.args[1].startswith("http://order1:5002/"))

    def test_blocked_lookups_do_not_advance_round_robin(self):
        self.update()
        with mock.patch("requests.request", side_effect=lookup_response) as http:
            self.assert_blocked(self.lookup())
            self.lookup(2)
        self.assertEqual("http://catalog1:5001/info/2", http.call_args.args[1])

    def test_consistency_protocol_stays_active_when_cache_disabled(self):
        self.module = frontend(CACHE_ENABLED="false")
        self.update()
        with mock.patch("requests.request", side_effect=lookup_response) as http:
            self.assert_blocked(self.lookup())
            http.assert_not_called()
            self.update("complete", outcome="synchronized")
            self.assertEqual(200, self.lookup().status_code)
            self.assertEqual(200, self.lookup().status_code)
            self.assertEqual(2, http.call_count)
            self.assertIsNone(self.module.lookup_cache.get(1))

    def delayed_lookup(self, complete, cache_enabled="true", backend_response=None):
        self.module = frontend(CACHE_ENABLED=cache_enabled)
        entered, release = Event(), Event()

        def delayed(method, url, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("Test failed to release delayed HTTP response")
            return backend_response or FakeResponse(200, book())

        with mock.patch("requests.request", side_effect=delayed), \
                ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self.lookup)
            try:
                self.assertTrue(entered.wait(5), "Lookup did not reach the mocked backend")
                self.assertEqual(200, self.update().status_code)
                if complete:
                    self.assertEqual(200, self.update("complete", outcome="synchronized").status_code)
            finally:
                release.set()
            self.assert_blocked(future.result(timeout=5))
        self.assertIsNone(self.module.lookup_cache.get(1))

    def test_invalidation_rejects_in_flight_lookup(self):
        self.delayed_lookup(complete=False)

    def test_delayed_old_response_after_completion_is_not_returned_or_cached(self):
        self.delayed_lookup(complete=True)
        with mock.patch("requests.request", return_value=FakeResponse(200, {**book(), "quantity": 6})) as http:
            self.assertEqual(6, self.lookup().get_json()["quantity"])
            self.assertEqual(6, self.lookup().get_json()["quantity"])
            http.assert_called_once()

    def test_delayed_response_is_rejected_with_caching_disabled(self):
        self.delayed_lookup(complete=True, cache_enabled="false")

    def test_old_in_flight_response_cannot_overwrite_new_generation_cache(self):
        entered, release = Event(), Event()

        def delayed_old_response(method, url, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("Delayed response was not released")
            return FakeResponse(200, book())

        with mock.patch("requests.request", side_effect=delayed_old_response) as http, \
                ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self.lookup)
            try:
                self.assertTrue(entered.wait(5))
                self.update()
                self.update("complete", outcome="synchronized")
                http.side_effect = lambda *args, **kwargs: FakeResponse(200, {**book(), "quantity": 6})
                self.assertEqual(6, self.lookup().get_json()["quantity"])
            finally:
                release.set()
            self.assert_blocked(future.result(timeout=5))
            self.assertEqual(6, self.lookup().get_json()["quantity"])
            self.assertEqual(2, http.call_count)

    def test_obsolete_error_response_is_also_rejected(self):
        self.delayed_lookup(complete=True, backend_response=FakeResponse(
            404, {"error": {"code": "not_found", "message": "missing"}}))

    def test_protocol_validation_rejects_invalid_requests_without_mutating_state(self):
        cases = [({}, 1, "begin"), ({"operation_id": "bad"}, 1, "begin"),
                 ({"operation_id": OP_A}, 0, "begin"),
                 ({"operation_id": OP_A}, 2**63, "begin"),
                 ({"operation_id": OP_A, "extra": True}, 1, "begin"),
                 ([OP_A], 1, "begin"),
                 ({"operation_id": OP_A}, 1, "complete"),
                 ({"operation_id": OP_A, "outcome": "success"}, 1, "complete"),
                 ({"operation_id": OP_A, "outcome": ["synchronized"]}, 1, "complete")]
        with self.module.app.test_client() as client:
            for payload, book_id, action in cases:
                with self.subTest(payload=payload, book_id=book_id, action=action):
                    response = client.post(f"/cache/updates/{book_id}/{action}", json=payload)
                    self.assertEqual(400, response.status_code)
            self.assertEqual(400, client.post("/cache/updates/1/begin", data="{",
                                            content_type="application/json").status_code)
        with mock.patch("requests.request", side_effect=lookup_response):
            self.assertEqual(200, self.lookup().status_code)

    def test_consistency_logs_include_operation_and_book(self):
        with self.assertLogs(self.module.app.logger, level="INFO") as logs:
            self.update()
            self.update("complete", outcome="synchronized")
        output = "\n".join(logs.output)
        self.assertIn("CACHE INVALIDATION", output)
        self.assertIn("UPDATE COMPLETE", output)
        self.assertIn(OP_A, output)
        self.assertIn("book_id=1", output)


if __name__ == "__main__":
    unittest.main()
