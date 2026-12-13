import json
import logging
import os
import sys
from collections import OrderedDict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from threading import BoundedSemaphore, Lock
from urllib.parse import quote, urlsplit

import requests
from flask import Flask, Response, jsonify, request
from werkzeug.exceptions import HTTPException

logging.basicConfig(level=logging.INFO, stream=sys.stdout)

app = Flask(__name__, static_folder=None)
app.config["CATALOG_URL"] = os.environ.get("CATALOG_URL", "http://localhost:5001")
app.config["ORDER_URL"] = os.environ.get("ORDER_URL", "http://localhost:5002")


def replica_urls(service):
    value = os.environ.get(f"{service}_URLS", "").strip()
    urls = value.split(",") if value else [app.config[f"{service}_URL"]]
    urls = tuple(url.strip().rstrip("/") for url in urls)
    for url in urls:
        parsed = urlsplit(url)
        # Accessing port also rejects nonnumeric and out-of-range port values.
        port = parsed.port
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or port == 0 or parsed.query or parsed.fragment):
            raise ValueError(f"{service}_URLS must contain HTTP(S) replica URLs")
    return urls


def cache_enabled():
    value = os.environ.get("CACHE_ENABLED", "true").strip().lower()
    if value not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
        raise ValueError("CACHE_ENABLED must be a boolean")
    return value in ("true", "1", "yes", "on")


class RoundRobin:
    """Select a replica atomically; each service owns an independent selector."""

    def __init__(self, urls):
        self._urls = tuple(urls)
        self._index = 0
        self._lock = Lock()

    def next_url(self):
        with self._lock:
            url = self._urls[self._index]
            self._index = (self._index + 1) % len(self._urls)
            return url


class LRUCache:
    """Serialize cache access, update tracking, and lookup generation checks."""

    def __init__(self, capacity, ledger=None):
        if capacity <= 0:
            raise ValueError("CACHE_CAPACITY must be a positive integer")
        self._capacity = capacity
        self._entries = OrderedDict()
        self._generations = {}
        self._pending = {}
        # Retain completed IDs so delayed duplicate requests cannot reopen updates.
        self._operations = {}
        self._lock = Lock()
        self.ledger = ledger
        self.admission = None
        if ledger:
            for operation, book, status in ledger.load():
                self._operations[operation] = (book, status)
                self._generations[book] = 1
                if status in ("pending", "failed"):
                    self._pending.setdefault(book, set()).add(operation)

    def get(self, book_id):
        with self._lock:
            content = self._entries.get(book_id)
            if content is not None:
                self._entries.move_to_end(book_id)
            return content

    def put(self, book_id, content):
        with self._lock:
            if self._pending.get(book_id):
                return None
            return self._put_locked(book_id, content)

    def _put_locked(self, book_id, content):
        self._entries[book_id] = content
        self._entries.move_to_end(book_id)
        if len(self._entries) > self._capacity:
            evicted_id, _ = self._entries.popitem(last=False)
            return evicted_id
        return None

    def start_lookup(self, book_id, use_cache):
        with self._lock:
            generation = self._generations.setdefault(book_id, 0)
            if (self.admission and self.admission.state != "ready") or self._pending.get(book_id):
                return generation, None, True
            content = self._entries.get(book_id) if use_cache else None
            if content is not None:
                self._entries.move_to_end(book_id)
            return generation, content, False

    def finish_lookup(self, book_id, generation, content):
        with self._lock:
            if ((self.admission and self.admission.state != "ready")
                    or self._pending.get(book_id) or self._generations.get(book_id, 0) != generation):
                return False, None
            evicted_id = self._put_locked(book_id, content) if content is not None else None
            return True, evicted_id

    def _update_status_locked(self, book_id, operation_id):
        pending = len(self._pending.get(book_id, ()))
        return {"book_id": book_id, "operation_id": operation_id,
                "status": self._operations[operation_id][1],
                "pending_updates": pending, "lookups_blocked": pending > 0}

    def begin_update(self, book_id, operation_id):
        with self._lock:
            existing = self._operations.get(operation_id)
            if existing is not None:
                if existing[0] != book_id:
                    raise ValueError("Operation ID already belongs to another book")
                return self._update_status_locked(book_id, operation_id)
            if self.ledger:
                self.ledger.record(book_id, operation_id, "pending")
            self._entries.pop(book_id, None)
            self._generations[book_id] = self._generations.get(book_id, 0) + 1
            self._operations[operation_id] = (book_id, "pending")
            self._pending.setdefault(book_id, set()).add(operation_id)
            return self._update_status_locked(book_id, operation_id)

    def complete_update(self, book_id, operation_id, outcome):
        with self._lock:
            existing = self._operations.get(operation_id)
            if existing is None:
                raise KeyError("Unknown operation ID")
            if existing[0] != book_id:
                raise ValueError("Operation ID belongs to another book")
            if existing[1] in ("synchronized", "rolled_back"):
                if existing[1] != outcome:
                    raise ValueError("Operation already completed with another outcome")
            else:
                if self.ledger:
                    self.ledger.record(book_id, operation_id, outcome)
                self._operations[operation_id] = (book_id, outcome)
                if outcome in ("synchronized", "rolled_back"):
                    self._pending[book_id].remove(operation_id)
                    if not self._pending[book_id]:
                        del self._pending[book_id]
                    self._generations[book_id] += 1
            return self._update_status_locked(book_id, operation_id)


app.config["CATALOG_URLS"] = replica_urls("CATALOG")
app.config["ORDER_URLS"] = replica_urls("ORDER")
app.config["CACHE_ENABLED"] = cache_enabled()
app.config["CACHE_CAPACITY"] = int(os.environ.get("CACHE_CAPACITY", "128"))
catalog_replicas = RoundRobin(app.config["CATALOG_URLS"])
order_replicas = RoundRobin(app.config["ORDER_URLS"])
from frontend.recovery import enabled, install, Ledger

recovery_enabled = enabled()
ledger = Ledger(os.environ["FRONTEND_RECOVERY_DB_PATH"]) if recovery_enabled else None
lookup_cache = LRUCache(app.config["CACHE_CAPACITY"], ledger)
admission = install(app, lookup_cache, ledger) if recovery_enabled else None

# Leave a Gunicorn thread available for begin/complete while purchases wait on Order.
forward_limit = int(os.environ.get("FRONTEND_FORWARD_LIMIT", "0"))
forward_slots = BoundedSemaphore(forward_limit) if forward_limit else None

HTTP_TIMEOUT = (2, 45)  # Allow Order's sequential HTTP calls and short DB writes.
MAX_INTEGER = 2**63 - 1
ERROR_MESSAGES = {
    "invalid_input": "Invalid request.",
    "not_found": "Book not found.",
    "insufficient_stock": "Insufficient stock.",
    "database_busy": "Database temporarily busy.",
    "database_error": "Database operation failed.",
    "database_unavailable": "Order database unavailable.",
    "service_unavailable": "Downstream service unavailable.",
    "bad_upstream": "Invalid downstream response.",
    "outcome_unknown": "Purchase outcome is unknown; do not retry automatically.",
    "http_error": "Request could not be handled.",
    "consistency_unavailable": "Book temporarily unavailable while catalog consistency is uncertain.",
    "update_not_found": "Update operation not found.",
    "update_conflict": "Update operation conflicts with its recorded state.",
}


def error_response(code, status, attempt_id=None):
    error = {"code": code, "message": ERROR_MESSAGES[code]}
    if attempt_id is not None:
        error["attempt_id"] = attempt_id
    return jsonify(error=error), status


@app.errorhandler(HTTPException)
def http_error(error):
    return error_response("http_error", error.code)


def valid_attempt_id(value):
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def valid_price(price):
    if type(price) not in (int, Decimal):
        return False
    price = Decimal(price)
    return (price.is_finite() and 0 <= price <= Decimal("92233720368547758.07")
            and price.as_tuple().exponent >= -2)


def valid_book_name(book):
    return isinstance(book, dict) and isinstance(book.get("title"), str) and bool(book["title"].strip())


def valid_timestamp(value):
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def valid_success(operation, data, item_number):
    if operation == "search":
        return isinstance(data, list) and all(
            valid_book_name(book) and type(book.get("id")) is int and 1 <= book["id"] <= MAX_INTEGER
            for book in data
        )
    if not valid_book_name(data) or not valid_price(data.get("price")):
        return False
    if operation == "info":
        return (
            type(data.get("id")) is int and data["id"] == item_number
            and isinstance(data.get("topic"), str) and bool(data["topic"].strip())
            and type(data.get("quantity")) is int and 0 <= data["quantity"] <= MAX_INTEGER
        )
    return (
        valid_attempt_id(data.get("attempt_id"))
        and type(data.get("book_id")) is int and data["book_id"] == item_number
        and type(data.get("quantity")) is int and data["quantity"] == 1
        and data.get("status") == "completed"
        and all(valid_timestamp(data.get(key)) for key in ("created_at", "updated_at"))
    )


def reject_constant(value):
    raise ValueError("Non-finite JSON number")


def forward(operation, path, item_number=None):
    app.logger.info("frontend operation=%s book_id=%s", operation, item_number)
    if admission and admission.protect_all:
        with lookup_cache._lock:
            recovering = admission.state != "ready"
        if recovering:
            return consistency_error(item_number)
    if operation != "info":
        return forward_request(operation, path, item_number)

    use_cache = app.config["CACHE_ENABLED"]
    generation, content, blocked = lookup_cache.start_lookup(item_number, use_cache)
    if blocked:
        return consistency_error(item_number)
    if content is not None:
        app.logger.info("CACHE HIT book_id=%s", item_number)
        app.logger.info("frontend operation=info status=200 attempt_id=none")
        return Response(content, status=200, mimetype="application/json")
    if use_cache:
        app.logger.info("CACHE MISS book_id=%s", item_number)

    # No cache lock is held across HTTP or JSON validation. Check even error
    # responses afterwards: an old 404 can be obsolete after a completed update.
    response = app.make_response(forward_request(operation, path, item_number))
    content = response.get_data() if use_cache and response.status_code == 200 else None
    accepted, evicted_id = lookup_cache.finish_lookup(item_number, generation, content)
    if not accepted:
        return consistency_error(item_number)
    if evicted_id is not None:
        app.logger.info("CACHE EVICTION book_id=%s", evicted_id)
    return response


def consistency_error(book_id):
    app.logger.info("frontend operation=info book_id=%s status=503 code=consistency_unavailable", book_id)
    response = app.make_response(error_response("consistency_unavailable", 503))
    response.headers["Retry-After"] = "1"
    return response


def forward_request(operation, path, item_number):
    if forward_slots is None:
        return call_replica(operation, path, item_number)
    if not forward_slots.acquire(blocking=False):
        return error_response("service_unavailable", 503)
    try:
        return call_replica(operation, path, item_number)
    finally:
        forward_slots.release()


def call_replica(operation, path, item_number):
    purchase = operation == "purchase"
    known_attempt_id = None
    base_url = (order_replicas if purchase else catalog_replicas).next_url()
    app.logger.info("frontend operation=%s selected_replica=%s", operation, base_url)
    try:
        # Disable redirects as well as retries so POST cannot be replayed.
        headers = {}
        if purchase and "Idempotency-Key" in request.headers:
            headers["Idempotency-Key"] = request.headers["Idempotency-Key"]
        with requests.request(
            "POST" if purchase else "GET", base_url.rstrip("/") + path,
            timeout=HTTP_TIMEOUT, allow_redirects=False, headers=headers,
        ) as response:
            data = json.loads(response.content, parse_float=Decimal, parse_constant=reject_constant)
            if purchase and isinstance(data, dict):
                candidate = data.get("attempt_id")
                if isinstance(data.get("error"), dict):
                    candidate = data["error"].get("attempt_id", candidate)
                if valid_attempt_id(candidate):
                    known_attempt_id = candidate
            expected_status = 201 if purchase else 200
            if response.status_code == expected_status and valid_success(operation, data, item_number):
                app.logger.info(
                    "frontend operation=%s status=%s attempt_id=%s", operation,
                    response.status_code, data.get("attempt_id", "none") if purchase else "none",
                )
                # Forward the original JSON bytes, preserving numeric values and fields.
                return Response(response.content, status=response.status_code, mimetype="application/json")
            if response.status_code in (400, 404, 405, 409, 500, 502, 503):
                error = data.get("error") if isinstance(data, dict) else None
                if isinstance(error, dict) and isinstance(error.get("message"), str):
                    code = error.get("code")
                    attempt_id = error.get("attempt_id")
                    if (isinstance(code, str) and code in ERROR_MESSAGES
                            and (attempt_id is None or valid_attempt_id(attempt_id))):
                        app.logger.info(
                            "frontend operation=%s status=%s code=%s attempt_id=%s",
                            operation, response.status_code, code, attempt_id or "none",
                        )
                        # Keep meaningful statuses/IDs, but never relay arbitrary diagnostics.
                        return error_response(code, response.status_code, attempt_id)
    except requests.RequestException:
        app.logger.warning("frontend operation=%s downstream unavailable", operation)
        return error_response("outcome_unknown" if purchase else "service_unavailable", 503, known_attempt_id)
    except (ValueError, UnicodeError, InvalidOperation, RecursionError):
        pass
    # A bad purchase response cannot prove whether Order completed the purchase.
    app.logger.warning("frontend operation=%s malformed response attempt_id=%s", operation, known_attempt_id)
    return error_response("outcome_unknown" if purchase else "bad_upstream", 502, known_attempt_id)


@app.get("/health")
def health():
    return jsonify(service="frontend", status="ok"), 200


@app.get("/search/<topic>")
def search(topic):
    return forward("search", "/search/" + quote(topic, safe=""))


@app.get("/info/<int:item_number>")
def info(item_number):
    return forward("info", f"/info/{item_number}", item_number)


def update_request(item_number, complete=False):
    data = request.get_json(silent=True)
    expected_keys = {"operation_id", "outcome"} if complete else {"operation_id"}
    if (not 1 <= item_number <= MAX_INTEGER or not isinstance(data, dict)
            or set(data) != expected_keys or not valid_attempt_id(data.get("operation_id"))):
        return error_response("invalid_input", 400)
    operation_id = data["operation_id"]
    if complete and data["outcome"] not in ("synchronized", "rolled_back", "failed"):
        return error_response("invalid_input", 400)
    try:
        if complete:
            result = lookup_cache.complete_update(item_number, operation_id, data["outcome"])
        else:
            result = lookup_cache.begin_update(item_number, operation_id)
    except KeyError:
        return error_response("update_not_found", 404)
    except ValueError:
        return error_response("update_conflict", 409)
    app.logger.info("%s book_id=%s operation_id=%s status=%s pending_updates=%s",
                    "UPDATE COMPLETE" if complete else "CACHE INVALIDATION",
                    item_number, operation_id, result["status"], result["pending_updates"])
    return jsonify(result), 200


@app.post("/cache/updates/<int:item_number>/begin")
def begin_update(item_number):
    return update_request(item_number)


@app.post("/cache/updates/<int:item_number>/complete")
def complete_update(item_number):
    return update_request(item_number, complete=True)


@app.post("/purchase/<int:item_number>")
def purchase(item_number):
    if not 1 <= item_number <= MAX_INTEGER or request.get_data().strip():
        return error_response("invalid_input", 400)
    return forward("purchase", f"/purchase/{item_number}", item_number)


app.logger.info("Frontend service started")
