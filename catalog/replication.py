"""Single-host SQLite coordination for the two Catalog processes."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import requests


class ConsistencyError(Exception):
    pass


class OperationConflict(Exception):
    pass


BOOK_SCHEMA = """(
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, topic TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (typeof(quantity) = 'integer' AND quantity >= 0),
    price_cents INTEGER NOT NULL CHECK (typeof(price_cents) = 'integer' AND price_cents >= 0)
)"""


class CatalogStore:
    def __init__(self, local, primary, mirror):
        self.local = Path(local).resolve()
        self.primary = Path(primary or local).resolve()
        self.mirror = Path(mirror).resolve() if mirror else None
        if self.local not in (self.primary, self.mirror) or self.primary == self.mirror:
            raise ValueError("Catalog needs distinct primary/mirror files and a local read member")

    def writer(self, create=False):
        mode = "rwc" if create else "rw"
        db = sqlite3.connect(self.primary.as_uri() + "?mode=" + mode, uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            if self.mirror:
                db.execute("ATTACH DATABASE ? AS mirror", (self.mirror.as_uri() + "?mode=" + mode,))
            for schema in (("main", "mirror") if self.mirror else ("main",)):
                if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] != "delete":
                    raise ConsistencyError("Catalog requires SQLite DELETE rollback journals")
                db.execute(f"PRAGMA {schema}.synchronous=FULL")
            return db
        except BaseException:
            db.close()
            raise

    def initialize(self, seeds):
        self.primary.parent.mkdir(parents=True, exist_ok=True)
        if self.mirror:
            self.mirror.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.writer(create=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT 1 FROM main.sqlite_master WHERE name='books'").fetchone()
            db.execute("CREATE TABLE IF NOT EXISTS main.books " + BOOK_SCHEMA)
            if self.mirror:
                initialized = db.execute("SELECT 1 FROM mirror.sqlite_master WHERE name='books'").fetchone()
                if initialized and not existing:
                    raise ConsistencyError("Primary catalog missing beside existing mirror")
                db.execute("CREATE TABLE IF NOT EXISTS mirror.books " + BOOK_SCHEMA)
                if not initialized:
                    db.execute("INSERT INTO mirror.books SELECT * FROM main.books")
                for left, right in (("main", "mirror"), ("mirror", "main")):
                    if db.execute(f"SELECT * FROM {left}.books EXCEPT SELECT * FROM {right}.books LIMIT 1").fetchone():
                        raise ConsistencyError("Existing catalog files disagree")
            for schema in (("main", "mirror") if self.mirror else ("main",)):
                db.executemany(f"INSERT INTO {schema}.books(id,title,topic,quantity,price_cents) "
                               "VALUES (?,?,?,10,1000) ON CONFLICT(id) DO NOTHING", seeds)
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                operation_id TEXT PRIMARY KEY, book_id INTEGER NOT NULL, delta INTEGER NOT NULL,
                cents INTEGER, result TEXT NOT NULL, status INTEGER NOT NULL)""")

    def mutate(self, operation_id, book_id, delta, cents, terminal, serialize):
        with closing(self.writer()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            book = db.execute("SELECT * FROM main.books WHERE id=?", (book_id,)).fetchone()
            if self.mirror and book != db.execute("SELECT * FROM mirror.books WHERE id=?", (book_id,)).fetchone():
                raise ConsistencyError("Catalog replicas disagree")
            previous = db.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
            if previous:
                if (previous["book_id"], previous["delta"], previous["cents"]) != (book_id, delta, cents):
                    raise OperationConflict("Operation ID belongs to a different mutation")
                return json.loads(previous["result"]), previous["status"]
            if terminal:
                raise ConsistencyError("Terminal Frontend operation has no durable Catalog result")

            if book is None:
                result, status = {"error": {"code": "not_found", "message": "Book not found."}}, 404
            elif book["quantity"] + delta < 0:
                result, status = {"error": {"code": "insufficient_stock", "message": "Insufficient stock."}}, 409
            elif book["quantity"] + delta > 2**63 - 1:
                result, status = {"error": {"code": "invalid_input", "message": "Resulting quantity exceeds SQLite range."}}, 400
            else:
                for schema in (("main", "mirror") if self.mirror else ("main",)):
                    db.execute(f"UPDATE {schema}.books SET quantity=quantity+?, price_cents=COALESCE(?, price_cents) "
                               "WHERE id=?", (delta, cents, book_id))
                book = db.execute("SELECT * FROM main.books WHERE id=?", (book_id,)).fetchone()
                if self.mirror and book != db.execute("SELECT * FROM mirror.books WHERE id=?", (book_id,)).fetchone():
                    raise ConsistencyError("Catalog post-update verification failed")
                result, status = serialize(book), 200
            db.execute("INSERT INTO operations VALUES (?,?,?,?,?,?)",
                       (operation_id, book_id, delta, cents, json.dumps(result), status))
            return result, status


def notify(url, book_id, operation_id, outcome=None, token=None):
    # A lost response can mean the callback succeeded. Only replay the identical callback.
    try:
        return callback(url, book_id, operation_id, outcome, token)
    except (requests.ConnectionError, requests.Timeout):
        return callback(url, book_id, operation_id, outcome, token)


def callback(url, book_id, operation_id, outcome, token=None):
    action = "complete" if outcome else "begin"
    payload = {"operation_id": operation_id}
    if outcome:
        payload["outcome"] = outcome
    with requests.post(f"{url}/cache/updates/{book_id}/{action}", json=payload,
                       allow_redirects=False, timeout=(2, 3),
                       **({"headers": {"X-Frontend-Token": token}} if token else {})) as response:
        if not outcome and response.status_code == 409:
            raise OperationConflict("Frontend already associated this ID with another book")
        if response.status_code != 200:
            raise ConsistencyError(f"Frontend {action} returned {response.status_code}")
        data = response.json()
    allowed = (outcome,) if outcome else ("pending", "failed", "synchronized", "rolled_back")
    if not isinstance(data, dict):
        raise ConsistencyError("Invalid Frontend acknowledgement")
    count, state = data.get("pending_updates"), data.get("status")
    if (type(data.get("book_id")) is not int or data["book_id"] != book_id
            or data.get("operation_id") != operation_id or state not in allowed
            or type(count) is not int or count < 0 or data.get("lookups_blocked") is not (count > 0)
            or (state in ("pending", "failed") and count == 0)):
        raise ConsistencyError("Invalid Frontend acknowledgement")
    return state
