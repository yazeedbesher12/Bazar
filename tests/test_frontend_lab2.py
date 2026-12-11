"""Frontend replica selection and caching tests; no live backend is required."""

import os
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import requests

from tests.test_bazar import FakeResponse, load_module


CATALOGS = "http://catalog1:5001,http://catalog2:5001"
ORDERS = "http://order1:5002,http://order2:5002"


def frontend(**settings):
    environment = {
        "CATALOG_URL": "http://catalog:5001",
        "ORDER_URL": "http://order:5002",
        "CATALOG_URLS": CATALOGS,
        "ORDER_URLS": ORDERS,
        "CACHE_ENABLED": "true",
        "CACHE_CAPACITY": "2",
        **settings,
    }
    with mock.patch.dict(os.environ, environment, clear=True):
        return load_module("bazar_frontend_lab2", "frontend/app.py")


def book(item_number=1):
    return {"id": item_number, "title": "DOS book", "topic": "distributed systems",
            "price": 12.5, "quantity": 7}


def lookup_response(method, url, **kwargs):
    return FakeResponse(200, book(int(url.rsplit("/", 1)[1])))


class ReplicaTests(unittest.TestCase):
    def test_round_robin_and_independent_service_counters(self):
        module = frontend(CACHE_ENABLED="false")
        with mock.patch("requests.request", return_value=FakeResponse(200, [])) as http, \
                module.app.test_client() as client:
            client.get("/search/topic")
            client.post("/purchase/1")
            client.get("/info/1")
            client.get("/search/topic")
            client.post("/purchase/2")
            client.post("/purchase/3")
        self.assertEqual([
            "http://catalog1:5001/search/topic", "http://order1:5002/purchase/1",
            "http://catalog2:5001/info/1", "http://catalog1:5001/search/topic",
            "http://order2:5002/purchase/2", "http://order1:5002/purchase/3",
        ], [call.args[1] for call in http.call_args_list])

    def test_legacy_single_replica_fallback(self):
        module = frontend(CATALOG_URLS="", ORDER_URLS="  ", CACHE_ENABLED="false")
        with mock.patch("requests.request", return_value=FakeResponse(200, [])) as http, \
                module.app.test_client() as client:
            client.get("/search/topic")
            client.get("/info/1")
            client.post("/purchase/1")
        self.assertEqual([
            "http://catalog:5001/search/topic", "http://catalog:5001/info/1",
            "http://order:5002/purchase/1",
        ], [call.args[1] for call in http.call_args_list])

    def test_unset_lists_use_legacy_defaults(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            module = load_module("bazar_frontend_defaults", "frontend/app.py")
        with mock.patch("requests.request", return_value=FakeResponse(200, [])) as http, \
                module.app.test_client() as client:
            client.get("/search/topic")
            client.post("/purchase/1")
        self.assertEqual(["http://localhost:5001/search/topic", "http://localhost:5002/purchase/1"],
                         [call.args[1] for call in http.call_args_list])

    def test_list_whitespace_trailing_slashes_and_url_precedence(self):
        module = frontend(CATALOG_URLS=" http://catalog1:5001/ , http://catalog2:5001/ ")
        with mock.patch("requests.request", return_value=FakeResponse(200, [])) as http, \
                module.app.test_client() as client:
            client.get("/search/topic")
            client.get("/search/topic")
        self.assertEqual(["http://catalog1:5001/search/topic", "http://catalog2:5001/search/topic"],
                         [call.args[1] for call in http.call_args_list])

    def test_thread_safe_distribution(self):
        module = frontend(CACHE_ENABLED="false")

        def search(_):
            with module.app.test_client() as client:
                return client.get("/search/topic").status_code

        with mock.patch("requests.request", return_value=FakeResponse(200, [])) as http, \
                ThreadPoolExecutor(max_workers=16) as executor:
            self.assertEqual([200] * 200, list(executor.map(search, range(200))))
        self.assertEqual(Counter({"http://catalog1:5001/search/topic": 100,
                                  "http://catalog2:5001/search/topic": 100}),
                         Counter(call.args[1] for call in http.call_args_list))

    def test_failed_purchase_is_never_retried(self):
        module = frontend()
        for exception in (requests.Timeout("timeout"), requests.ConnectionError("lost response")):
            with self.subTest(exception=type(exception)), \
                    mock.patch("requests.request", side_effect=exception) as http, \
                    module.app.test_client() as client:
                response = client.post("/purchase/1")
                self.assertEqual(503, response.status_code)
                self.assertEqual("outcome_unknown", response.get_json()["error"]["code"])
                http.assert_called_once()
                self.assertFalse(http.call_args.kwargs["allow_redirects"])

    def test_invalid_replica_lists_fail_at_startup(self):
        for setting in ("CATALOG_URLS", "ORDER_URLS"):
            for value in ("http://one:5001,", ",", "ftp://one", "http://",
                          "http://one:abc", "http://one:70000"):
                with self.subTest(setting=setting, value=value), self.assertRaises(ValueError):
                    frontend(**{setting: value})


class LookupCacheTests(unittest.TestCase):
    def setUp(self):
        self.module = frontend()

    def test_miss_then_hit_preserves_raw_response_and_skips_replica_turn(self):
        raw = b'{"id":1,"title":"DOS book","topic":"distributed systems","price":12.50,"quantity":7,"extra":true}'
        with mock.patch("requests.request", return_value=FakeResponse(200, raw)) as http, \
                self.module.app.test_client() as client:
            first = client.get("/info/1")
            second = client.get("/info/1")
            self.assertEqual((200, raw, "application/json"),
                             (second.status_code, second.data, second.mimetype))
            self.assertEqual(first.data, second.data)
            http.assert_called_once()
            client.get("/search/topic")
            self.assertEqual("http://catalog2:5001/search/topic", http.call_args.args[1])

    def test_misses_are_cached_by_book_id(self):
        with mock.patch("requests.request", side_effect=lookup_response) as http, \
                self.module.app.test_client() as client:
            for item_number in (1, 2, 1, 2):
                self.assertEqual(book(item_number), client.get(f"/info/{item_number}").get_json())
            self.assertEqual(2, http.call_count)

    def test_lru_hit_promotes_entry_before_eviction(self):
        with mock.patch("requests.request", side_effect=lookup_response) as http, \
                self.module.app.test_client() as client:
            for item_number in (1, 2, 1, 3, 1, 2):
                self.assertEqual(200, client.get(f"/info/{item_number}").status_code)
        self.assertEqual(["1", "2", "3", "2"],
                         [call.args[1].rsplit("/", 1)[1] for call in http.call_args_list])

    def test_capacity_one_evicts_previous_book(self):
        module = frontend(CACHE_CAPACITY="1")
        with mock.patch("requests.request", side_effect=lookup_response) as http, \
                module.app.test_client() as client:
            for item_number in (1, 2, 1):
                client.get(f"/info/{item_number}")
        self.assertEqual(3, http.call_count)

    def test_disabled_caching_always_reads_backend(self):
        for value in ("false", "0", "no", "off"):
            with self.subTest(value=value):
                module = frontend(CACHE_ENABLED=value)
                with mock.patch("requests.request", side_effect=[FakeResponse(200, book()),
                         FakeResponse(200, {**book(), "quantity": 6})]) as http, \
                        module.app.test_client() as client:
                    client.get("/info/1")
                    self.assertEqual(6, client.get("/info/1").get_json()["quantity"])
                    self.assertEqual(2, http.call_count)

    def test_failed_or_invalid_lookup_is_never_cached(self):
        failures = [FakeResponse(404, {"error": {"code": "not_found", "message": "missing"}}),
                    FakeResponse(503, {"error": {"code": "service_unavailable", "message": "offline"}}),
                    FakeResponse(200, {**book(), "quantity": -1}),
                    FakeResponse(200, {**book(), "id": 2}), FakeResponse(200, b"not-json"),
                    requests.ConnectionError("offline")]
        for failure in failures:
            # Keep each case independent of successful responses in earlier cases.
            module = frontend()
            with self.subTest(failure=failure), \
                    mock.patch("requests.request", side_effect=[failure, FakeResponse(200, book())]) as http, \
                    module.app.test_client() as client:
                self.assertNotEqual(200, client.get("/info/1").status_code)
                self.assertEqual(book(), client.get("/info/1").get_json())
                self.assertEqual(2, http.call_count)

    def test_search_purchase_and_update_are_never_cached(self):
        receipt = {"attempt_id": "a" * 32, "book_id": 1, "title": "DOS book", "price": 12.5,
                   "quantity": 1, "status": "completed", "created_at": "2026-12-11T00:00:00+00:00",
                   "updated_at": "2026-12-11T00:00:01+00:00"}
        with mock.patch("requests.request", side_effect=[FakeResponse(200, book()),
                 FakeResponse(200, []), FakeResponse(200, []),
                 FakeResponse(201, receipt), FakeResponse(201, receipt)]) as http, \
                self.module.app.test_client() as client:
            client.get("/info/1")
            for _ in range(2):
                self.assertEqual(200, client.get("/search/topic").status_code)
            for _ in range(2):
                self.assertEqual(receipt, client.post("/purchase/1").get_json())
            self.assertEqual(404, client.patch("/update/1", json={"price": 2}).status_code)
            self.assertEqual(book(), client.get("/info/1").get_json())
            self.assertEqual(5, http.call_count)

    def test_health_and_invalid_purchase_never_contact_replicas(self):
        with mock.patch("requests.request") as http, self.module.app.test_client() as client:
            self.assertEqual({"service": "frontend", "status": "ok"}, client.get("/health").get_json())
            self.assertEqual(400, client.post("/purchase/1", data="{}").status_code)
            self.assertEqual(405, client.get("/purchase/1").status_code)
            http.assert_not_called()

    def test_logs_cache_events_and_selected_replica(self):
        with self.assertLogs(self.module.app.logger, level="INFO") as logs, \
                mock.patch("requests.request", side_effect=lookup_response), \
                self.module.app.test_client() as client:
            for item_number in (1, 1, 2, 3):
                client.get(f"/info/{item_number}")
        output = "\n".join(logs.output)
        for message in ("CACHE HIT", "CACHE MISS", "CACHE EVICTION", "http://catalog1:5001",
                        "http://catalog2:5001", "frontend operation=info status=200"):
            self.assertIn(message, output)

    def test_concurrent_cache_get_put_remain_bounded(self):
        cache = self.module.LRUCache(3)

        def access(index):
            key = index % 10
            cache.put(key, str(key).encode())
            value = cache.get(key)
            self.assertIn(value, (None, str(key).encode()))

        with ThreadPoolExecutor(max_workers=16) as executor:
            list(executor.map(access, range(1000)))
        remaining = [key for key in range(10) if cache.get(key) is not None]
        self.assertEqual(3, len(remaining))

    def test_invalid_cache_configuration_fails_at_startup(self):
        for settings in ({"CACHE_ENABLED": "maybe"}, {"CACHE_CAPACITY": "0"},
                         {"CACHE_CAPACITY": "-1"}, {"CACHE_CAPACITY": "1.5"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                frontend(**settings)


if __name__ == "__main__":
    unittest.main()
