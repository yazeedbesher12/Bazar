import json
import logging
import os
import sqlite3
import sys
from uuid import uuid4

import requests
from catalog.replication import CatalogStore, ConsistencyError, OperationConflict, notify
from decimal import Decimal, InvalidOperation

from flask import Flask, g, jsonify, request
from werkzeug.exceptions import HTTPException

logging.basicConfig(level=logging.INFO, stream=sys.stdout)

app = Flask(__name__, static_folder=None)
app.config["CATALOG_DB_PATH"] = os.environ.get("CATALOG_DB_PATH", "/data/catalog.sqlite3")

MAX_INTEGER = 2**63 - 1
MAX_PRICE = Decimal("92233720368547758.07")
SEED_BOOKS = (
    (1, "How to get a good grade in DOS in 40 minutes a day.", "distributed systems"),
    (2, "RPCs for Noobs.", "distributed systems"),
    (3, "Xen and the Art of Surviving Undergraduate School.", "undergraduate school"),
    (4, "Cooking for the Impatient Undergrad.", "undergraduate school"),
    (5, "How to finish Project 3 on time", "computer science"),
    (6, "Why theory classes are so hard.", "computer science"),
    (7, "Spring in the Pioneer Valley", "regional interest"),
)


frontend_urls = tuple(url.strip().rstrip("/") for url in
                      os.environ.get("CATALOG_FRONTEND_URLS", "http://localhost:5000").split(",") if url.strip())
rest_mode = bool(os.environ.get("CATALOG_REPLICA_ROLE"))
if rest_mode:
    from catalog.rest_replication import install
    rest_store = None  # Installed below once serializers and routes are defined.
    store = CatalogStore(app.config["CATALOG_DB_PATH"], None, None)
else:
    store = CatalogStore(app.config["CATALOG_DB_PATH"], os.environ.get("CATALOG_PRIMARY_PATH"),
                         os.environ.get("CATALOG_MIRROR_PATH"))
    if store.mirror and not frontend_urls:
        raise ValueError("Replicated Catalog requires CATALOG_FRONTEND_URLS")


def connect_db():
    connection = sqlite3.connect(store.local.as_uri() + "?mode=rw", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_db():
    store.initialize(SEED_BOOKS)


def get_db():
    if "db" not in g:
        g.db = connect_db()
    return g.db


@app.teardown_appcontext
def close_db(exception):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def error_response(code, message, status):
    return jsonify(error={"code": code, "message": message}), status


@app.errorhandler(HTTPException)
def http_error(error):
    return error_response("http_error", error.name, error.code)


@app.errorhandler(sqlite3.Error)
def database_error(error):
    connection = g.get("db")
    if connection is not None:
        connection.rollback()
    # Extended SQLite result codes retain the base code in their low byte.
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        app.logger.warning("Catalog database busy")
        return error_response("database_busy", "Database temporarily busy; retry later.", 503)
    app.logger.error("Catalog database operation failed")
    return error_response("database_error", "Database operation failed.", 500)


def book_json(book):
    return {
        "id": book["id"],
        "title": book["title"],
        "topic": book["topic"],
        "quantity": book["quantity"],
        "price": book["price_cents"] / 100,
    }


@app.get("/health")
def health():
    return jsonify(service="catalog", status="ok"), 200


@app.get("/search/<topic>")
def search(topic):
    books = get_db().execute(
        "SELECT id, title FROM books WHERE topic = ? COLLATE NOCASE ORDER BY id",
        (topic.strip(),),
    ).fetchall()
    return jsonify([dict(book) for book in books])


@app.get("/info/<int:item_number>")
def info(item_number):
    if item_number > MAX_INTEGER:
        return error_response("not_found", "Book not found.", 404)
    book = (rest_store.read(item_number) if rest_mode else
            get_db().execute("SELECT * FROM books WHERE id = ?", (item_number,)).fetchone())
    if book is None:
        return error_response("not_found", "Book not found.", 404)
    return jsonify(book_json(book))


@app.patch("/update/<int:item_number>")
def update(item_number):
    if not request.is_json:
        return error_response("invalid_input", "A JSON object is required.", 400)
    try:
        # Parse decimal tokens directly to avoid rounding before price validation.
        payload = json.loads(request.get_data(), parse_float=Decimal, parse_constant=Decimal)
    except (ValueError, UnicodeError, InvalidOperation, RecursionError):
        return error_response("invalid_input", "Invalid JSON.", 400)
    if not isinstance(payload, dict) or not payload or payload.keys() - {"price", "quantity_delta"}:
        return error_response("invalid_input", "Supply only price, quantity_delta, or both.", 400)

    price_cents = None
    if "price" in payload:
        price = payload["price"]
        if type(price) not in (int, Decimal):
            return error_response("invalid_input", "Price must be a number.", 400)
        price = Decimal(price)
        if (
            not price.is_finite() or price < 0 or price > MAX_PRICE
            or price.as_tuple().exponent < -2
        ):
            return error_response(
                "invalid_input",
                "Price must be nonnegative, fit SQLite, and have at most two decimal places.",
                400,
            )
        price_cents = 0 if price == 0 else int(price * 100)

    delta = payload.get("quantity_delta", 0)
    if type(delta) is not int or not -MAX_INTEGER <= delta <= MAX_INTEGER:
        return error_response("invalid_input", "quantity_delta must be an integer within the SQLite range.", 400)
    if item_number > MAX_INTEGER:
        return error_response("not_found", "Book not found.", 404)

    if item_number == 0:
        return error_response("not_found", "Book not found.", 404)
    operation_id = request.headers.get("Idempotency-Key", uuid4().hex)
    if len(operation_id) != 32 or any(c not in "0123456789abcdef" for c in operation_id):
        return error_response("invalid_input", "Invalid Idempotency-Key.", 400)

    if rest_mode:
        g.rest_operation_id = operation_id
        result = rest_store.execute(operation_id, dict(book_id=item_number, delta=delta, cents=price_cents), book_json)
        response = jsonify(result["result"])
        response.headers["Idempotency-Key"] = operation_id
        return response, result["status"]

    app.logger.info("Catalog update book_id=%s operation_id=%s", item_number, operation_id)
    begun = []
    completing = False
    try:
        terminal = False
        for url in frontend_urls:
            state = notify(url, item_number, operation_id)
            begun.append(url)
            terminal = terminal or state in ("synchronized", "rolled_back")
        result, status = store.mutate(operation_id, item_number, delta, price_cents, terminal, book_json)
        completing = True
        for url in begun:
            notify(url, item_number, operation_id, "synchronized" if status == 200 else "rolled_back")
    except OperationConflict as error:
        result, status = {"error": {"code": "update_conflict", "message": str(error)}}, 409
    except (ConsistencyError, sqlite3.Error, requests.RequestException) as error:
        app.logger.warning("Catalog operation_id=%s book_id=%s uncertain: %s", operation_id, item_number, error)
        if not completing:
            for url in begun:
                try:
                    notify(url, item_number, operation_id, "failed")
                except (ConsistencyError, requests.RequestException):
                    app.logger.warning("Failure acknowledgement unavailable operation_id=%s", operation_id)
        result, status = {"error": {"code": "consistency_unavailable",
                                    "message": "Catalog update could not be confirmed."}}, 503
    response = jsonify(result)
    response.headers["Idempotency-Key"] = operation_id
    return response, status


if rest_mode:
    rest_store = install(app, SEED_BOOKS, frontend_urls, book_json)
else:
    initialize_db()
app.logger.info("Catalog service started")
