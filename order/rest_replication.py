"""Independent Order ledgers, fixed-primary REST event replication."""

import hashlib
import hmac
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import BoundedSemaphore, Lock
from urllib.parse import urlsplit

import requests
from flask import g, jsonify, request


class Unavailable(Exception):
    pass


class Conflict(Exception):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def valid_id(value):
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class OrderReplica:
    def __init__(self, app, catalog_request, read_json, price_cents, catalog_error, serialize, errors):
        self.app = app
        self.catalog_request = catalog_request
        self.read_json = read_json
        self.price_cents = price_cents
        self.catalog_error = catalog_error
        self.serialize = serialize
        self.errors = dict(errors, service_unavailable=(503, "Downstream service unavailable."),
                           outcome_unknown=(503, "Purchase outcome is unknown; do not retry automatically."))
        self.local = Path(app.config["ORDER_DB_PATH"]).resolve()
        self.role = os.environ["ORDER_REPLICA_ROLE"]
        self.node = os.environ["ORDER_REPLICA_ID"]
        self.peer_id = os.environ["ORDER_PEER_ID"]
        self.url = os.environ["ORDER_SELF_URL"].rstrip("/")
        self.peer = os.environ["ORDER_PEER_URL"].rstrip("/")
        self.epoch = os.environ["ORDER_REPLICATION_EPOCH"]
        self.token = os.environ["ORDER_REPLICATION_TOKEN"]
        self.catalog_url = os.environ["ORDER_CATALOG_PRIMARY_URL"].rstrip("/")
        self.catalog_token = os.environ["ORDER_CATALOG_REPLICATION_TOKEN"]
        if (self.role not in ("primary", "secondary") or not self.node or not self.peer_id
                or self.node == self.peer_id or self.url == self.peer or not self.epoch
                or len(self.token) < 32 or len(self.catalog_token) < 32 or self.token == self.catalog_token):
            raise ValueError("Invalid Order REST membership or separate credentials")
        for url in (self.url, self.peer, self.catalog_url):
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.query or parsed.fragment:
                raise ValueError("Invalid replica URL")
        self.lock = Lock()
        capacity = int(os.environ.get("ORDER_COORDINATOR_CAPACITY", "1"))
        if capacity not in (1, 2):
            raise ValueError("ORDER_COORDINATOR_CAPACITY must be 1 or 2")
        self.admission = BoundedSemaphore(capacity)
        self.process_lock = open(str(self.local) + ".replica-lock", "a+b")
        self.process_lock.write(b"0")
        self.process_lock.flush()
        self.process_lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.process_lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.process_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.process_lock.close()
            raise ValueError("Another Order process owns this database")
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS rest_order_membership (identity TEXT NOT NULL)")
            identity = canonical(self.identity())
            old = db.execute("SELECT identity FROM rest_order_membership").fetchone()
            if old and old["identity"] != identity:
                raise ValueError("Stored Order membership differs; offline migration required")
            if not old:
                db.execute("INSERT INTO rest_order_membership VALUES (?)", (identity,))
            db.execute("""CREATE TABLE IF NOT EXISTS rest_order_events (
                sequence INTEGER PRIMARY KEY, attempt_id TEXT NOT NULL,
                version INTEGER NOT NULL, envelope TEXT NOT NULL,
                UNIQUE(attempt_id,version))""")

    def identity(self):
        return dict(node=self.node, peer_id=self.peer_id, role=self.role,
                    url=self.url, peer=self.peer, epoch=self.epoch)

    def db(self):
        db = sqlite3.connect(self.local.as_uri() + "?mode=rw", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        return db

    def event(self, sequence):
        with closing(self.db()) as db:
            row = db.execute("SELECT envelope FROM rest_order_events WHERE sequence=?", (sequence,)).fetchone()
            return json.loads(row[0]) if row else None

    def latest(self, attempt_id, db):
        row = db.execute("SELECT envelope FROM rest_order_events WHERE attempt_id=? ORDER BY version DESC LIMIT 1",
                         (attempt_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def snapshot(self):
        with closing(self.db()) as db, db:
            db.execute("BEGIN")
            return dict(identity=self.identity(),
                        events=[json.loads(r[0]) for r in db.execute(
                            "SELECT envelope FROM rest_order_events ORDER BY sequence")],
                        attempts=[dict(r) for r in db.execute("SELECT * FROM attempts ORDER BY attempt_id")])

    def remote(self, method, path, payload=None):
        with requests.request(method, self.peer + "/internal/order" + path, json=payload,
                              headers={"X-Order-Token": self.token}, timeout=(2, 5),
                              allow_redirects=False) as r:
            if r.status_code == 409:
                raise Conflict("Order peer rejected conflicting state")
            if r.status_code != 200:
                raise Unavailable("Order peer did not acknowledge")
            value = r.json()
        if not isinstance(value, dict):
            raise Unavailable("Invalid Order acknowledgement")
        return value

    def peer_snapshot(self):
        peer = self.remote("GET", "/snapshot")
        expected = dict(node=self.peer_id, peer_id=self.node,
                        role="secondary" if self.role == "primary" else "primary",
                        url=self.peer, peer=self.url, epoch=self.epoch)
        if peer.get("identity") != expected:
            raise Unavailable("Order peer membership mismatch")
        return peer

    def agreement(self):
        local, peer = self.snapshot(), self.peer_snapshot()
        if local["events"] != peer.get("events") or local["attempts"] != peer.get("attempts"):
            raise Unavailable("Order ledgers need reconciliation")
        return local

    def inspect(self, attempt_id):
        view = self.agreement()
        return next((row for row in view["attempts"] if row["attempt_id"] == attempt_id), None)

    def apply(self, envelope):
        validate_event(envelope, self.errors)
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT envelope FROM rest_order_events WHERE sequence=?",
                             (envelope["sequence"],)).fetchone()
            if old:
                if old[0] != canonical(envelope):
                    raise Conflict("Event sequence already has another value")
                return envelope
            next_sequence = db.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM rest_order_events").fetchone()[0]
            if next_sequence != envelope["sequence"]:
                raise Conflict("Event sequence gap")
            row = envelope["record"]
            previous = self.latest(row["attempt_id"], db)
            if envelope["version"] != (previous["version"] + 1 if previous else 1):
                raise Conflict("Attempt version gap")
            if envelope["previous"] != (fingerprint(previous) if previous else None):
                raise Conflict("Previous event fingerprint mismatch")
            if previous:
                before = previous["record"]
                if (before["book_id"], before["created_at"]) != (row["book_id"], row["created_at"]):
                    raise Conflict("Attempt identity changed")
                allowed = {("reserved", "pending"): {("dispatch", "pending"), ("outcome", "failed")},
                           ("dispatch", "pending"): {("outcome", "completed"), ("outcome", "failed"), ("outcome", "unknown")},
                           ("outcome", "unknown"): {("outcome", "completed"), ("outcome", "failed")}}
                if (envelope["phase"], row["status"]) not in allowed.get((previous["phase"], before["status"]), set()):
                    raise Conflict("Invalid attempt transition")
            else:
                if envelope["phase"] != "reserved" or row["status"] != "pending":
                    raise Conflict("First event must reserve a pending attempt")
                if db.execute("SELECT 1 FROM attempts WHERE attempt_id=?", (row["attempt_id"],)).fetchone():
                    raise Conflict("Legacy attempt requires explicit migration")
            db.execute("INSERT INTO rest_order_events VALUES (?,?,?,?)",
                       (envelope["sequence"], row["attempt_id"], envelope["version"], canonical(envelope)))
            db.execute("""INSERT INTO attempts
                (attempt_id,book_id,title,price_cents,created_at,updated_at,status,error_code)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(attempt_id) DO UPDATE SET title=excluded.title,
                price_cents=excluded.price_cents, updated_at=excluded.updated_at,
                status=excluded.status,error_code=excluded.error_code""",
                       tuple(row[k] for k in ("attempt_id", "book_id", "title", "price_cents",
                                              "created_at", "updated_at", "status", "error_code")))
        return envelope

    def sync(self):
        peer = self.peer_snapshot()
        local = self.snapshot()
        events = peer.get("events")
        if not isinstance(events, list) or local["events"][:len(events)] != events:
            raise Conflict("Peer event history is not a primary prefix")
        for event in local["events"][len(events):]:
            value = self.remote("POST", "/events", event)
            if value != event:
                raise Unavailable("Peer acknowledged a different event")
        self.agreement()

    def publish(self, row, phase):
        with closing(self.db()) as db:
            previous = self.latest(row["attempt_id"], db)
            seq = db.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM rest_order_events").fetchone()[0]
        event = dict(sequence=seq, version=previous["version"] + 1 if previous else 1,
                     phase=phase, record=row, previous=fingerprint(previous) if previous else None,
                     fingerprint=fingerprint({"attempt_id": row["attempt_id"], "book_id": row["book_id"], "quantity": 1}))
        self.apply(event)
        self.sync()

    def response(self, row):
        if row["status"] == "completed":
            return dict(body=self.serialize(row), status=201)
        code = row["error_code"] if row["status"] == "failed" else "outcome_unknown"
        status, message = self.errors.get(code, self.errors["outcome_unknown"])
        return dict(body={"error": {"code": code, "message": message, "attempt_id": row["attempt_id"]}}, status=status)

    def acquire(self):
        if not self.admission.acquire(blocking=False):
            raise Unavailable("Order coordinator busy")
        self.lock.acquire()

    def purchase(self, attempt_id, book_id):
        if self.role == "secondary":
            self.peer_snapshot()
            return self.remote("POST", "/coordinate", dict(attempt_id=attempt_id, book_id=book_id))
        self.acquire()
        try:
            # Check fingerprint before agreement so conflicting replays stay conflicts.
            with closing(self.db()) as db:
                existing = db.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
                if existing and existing["book_id"] != book_id:
                    raise Conflict("Attempt belongs to another book")
                legacy = existing and self.latest(attempt_id, db) is None
            if legacy:
                raise Unavailable("Legacy attempt requires explicit migration")
            self.agreement()
            if existing:
                return self.response(dict(existing))
            try:
                with self.catalog_request("GET", f"/info/{book_id}") as r:
                    book = self.read_json(r)
                    if r.status_code != 200:
                        code = self.catalog_error(r, book)
                        if code:
                            status, message = self.errors[code]
                            return dict(body={"error": {"code": code, "message": message}}, status=status)
                        code = "service_unavailable" if r.status_code >= 500 else "bad_upstream"
                        return dict(body={"error": {"code": code, "message": "Catalog unavailable or invalid response."}},
                                    status=503 if r.status_code >= 500 else 502)
                    cents = self.price_cents(book, book_id)
            except requests.RequestException:
                return dict(body={"error": {"code": "service_unavailable", "message": "Catalog unavailable."}}, status=503)
            except (ValueError, UnicodeError, ArithmeticError):
                return dict(body={"error": {"code": "bad_upstream", "message": "Invalid Catalog response."}}, status=502)
            now = timestamp()
            row = dict(attempt_id=attempt_id, book_id=book_id, title=book["title"], price_cents=cents,
                       created_at=now, updated_at=now, status="pending", error_code=None)
            self.publish(row, "reserved")
            self.publish(dict(row, updated_at=timestamp()), "dispatch")
            # There is exactly one business PATCH, after both durable intents.
            try:
                with self.catalog_request("PATCH", f"/update/{book_id}",
                                          json={"quantity_delta": -1},
                                          headers={"Idempotency-Key": attempt_id}) as r:
                    result = self.read_json(r)
                    if r.status_code == 200:
                        cents = self.price_cents(result, book_id)
                        row.update(status="completed", title=result["title"], price_cents=cents)
                    else:
                        code = self.catalog_error(r, result)
                        if code:
                            row.update(status="failed", error_code=code)
                        else:
                            row.update(status="unknown", error_code="outcome_unknown")
            except (requests.RequestException, ValueError, ArithmeticError, UnicodeError):
                row.update(status="unknown", error_code="outcome_unknown")
            row["updated_at"] = timestamp()
            try:
                self.publish(row, "outcome")
            except Conflict as error:
                # The stock request has already been dispatched. A replication
                # conflict cannot establish that the purchase had no effect.
                raise Unavailable("Order finalization requires reconciliation") from error
            return self.response(row)
        finally:
            self.lock.release()
            self.admission.release()

    def catalog_status(self, attempt_id, book_id):
        with requests.get(self.catalog_url + "/internal/catalog/operations/" + attempt_id,
                          headers={"X-Catalog-Token": self.catalog_token}, timeout=(2, 5),
                          allow_redirects=False) as r:
            if r.status_code == 404:
                return None
            if r.status_code != 200:
                raise Unavailable("Catalog operation status unavailable")
            result = r.json()
        if not isinstance(result, dict) or not isinstance(result.get("envelope"), dict):
            raise Unavailable("Invalid Catalog journal response")
        env = result["envelope"]
        if (env.get("operation_id") != attempt_id or env.get("command") !=
                {"book_id": book_id, "delta": -1, "cents": None}):
            raise Conflict("Catalog operation belongs to another mutation")
        return result

    def recover(self, attempt_id):
        if self.role != "primary":
            raise Conflict("Recovery belongs to the fixed Order primary")
        self.acquire()
        try:
            self.sync()  # Repeat event replication only, never a Catalog mutation.
            with closing(self.db()) as db:
                event = self.latest(attempt_id, db)
            if event is None:
                raise Conflict("No durable REST attempt")
            row = event["record"]
            if row["status"] in ("completed", "failed"):
                return self.response(row)
            if event["phase"] == "reserved":
                # No dispatch intent was written, so this attempt can be safely closed.
                row = dict(row, status="failed", error_code="service_unavailable", updated_at=timestamp())
                self.publish(row, "outcome")
                return self.response(row)
            operation = self.catalog_status(attempt_id, row["book_id"])
            if operation and operation.get("state") == "done":
                env = operation["envelope"]
                result = env.get("result")
                if env.get("status") == 200:
                    cents = self.price_cents(json.loads(json.dumps(result), parse_float=Decimal),
                                             row["book_id"])
                    row = dict(row, status="completed", error_code=None, title=result["title"], price_cents=cents)
                else:
                    error = result.get("error", {}) if isinstance(result, dict) else {}
                    code = error.get("code")
                    if code not in self.errors or self.errors[code][0] != env.get("status"):
                        raise Unavailable("Unrecognized Catalog outcome")
                    row = dict(row, status="failed", error_code=code)
            elif row["status"] == "unknown":
                return self.response(row)
            else:
                row = dict(row, status="unknown", error_code="outcome_unknown")
            row["updated_at"] = timestamp()
            self.publish(row, "outcome")
            return self.response(row)
        finally:
            self.lock.release()
            self.admission.release()


def validate_event(event, errors):
    if not isinstance(event, dict) or set(event) != {"sequence", "version", "phase", "record", "previous", "fingerprint"}:
        raise ValueError("Invalid event shape")
    if any(type(event[k]) is not int or not 1 <= event[k] <= 2**63 - 1 for k in ("sequence", "version")):
        raise ValueError("Invalid event sequence")
    row = event["record"]
    if not isinstance(row, dict) or set(row) != {
            "attempt_id", "book_id", "title", "price_cents", "created_at", "updated_at", "status", "error_code"}:
        raise ValueError("Invalid attempt record")
    if not valid_id(row["attempt_id"]) or type(row["book_id"]) is not int or not 1 <= row["book_id"] <= 2**63 - 1:
        raise ValueError("Invalid attempt identity")
    if type(row["price_cents"]) is not int or not 0 <= row["price_cents"] <= 2**63 - 1:
        raise ValueError("Invalid attempt price")
    if not isinstance(row["title"], str) or not row["title"].strip():
        raise ValueError("Invalid attempt title")
    for key in ("created_at", "updated_at"):
        if not isinstance(row[key], str) or datetime.fromisoformat(row[key]).utcoffset() is None:
            raise ValueError("Invalid attempt timestamp")
    if row["status"] not in ("pending", "completed", "failed", "unknown"):
        raise ValueError("Invalid attempt status")
    if event["phase"] not in ("reserved", "dispatch", "outcome"):
        raise ValueError("Invalid event phase")
    if row["status"] in ("pending", "completed") and row["error_code"] is not None:
        raise ValueError("Unexpected error code")
    if row["status"] in ("failed", "unknown") and row["error_code"] not in errors:
        raise ValueError("Unknown error code")
    expected = fingerprint({"attempt_id": row["attempt_id"], "book_id": row["book_id"], "quantity": 1})
    if expected != event["fingerprint"]:
        raise Conflict("Request fingerprint differs")


def install(app, catalog_request, read_json, price_cents, catalog_error, serialize, errors):
    store = OrderReplica(app, catalog_request, read_json, price_cents, catalog_error, serialize, errors)

    @app.before_request
    def authenticate():
        if request.path.startswith("/internal/order"):
            if not hmac.compare_digest(request.headers.get("X-Order-Token", ""), store.token):
                return jsonify(error={"code": "http_error", "message": "Internal access denied."}), 403

    @app.errorhandler(Unavailable)
    @app.errorhandler(requests.RequestException)
    @app.errorhandler(sqlite3.Error)
    def unavailable(error):
        app.logger.warning("Order REST attempt_id=%s uncertain: %s", g.get("attempt_id", "none"), error)
        body = {"code": "outcome_unknown", "message": store.errors["outcome_unknown"][1]}
        if g.get("attempt_id"):
            body["attempt_id"] = g.attempt_id
        return jsonify(error=body), 503

    @app.errorhandler(Conflict)
    def conflict(error):
        body = {"code": "update_conflict", "message": str(error)}
        if g.get("attempt_id"):
            body["attempt_id"] = g.attempt_id
        return jsonify(error=body), 409

    @app.get("/internal/order/snapshot")
    def snapshot():
        return jsonify(store.snapshot())

    @app.get("/internal/order/events/<int:sequence>")
    def inspect_event(sequence):
        event = store.event(sequence)
        if event is None:
            return jsonify(error={"code": "not_found", "message": "Event not found."}), 404
        return jsonify(event)

    @app.get("/internal/order/attempts/<attempt_id>")
    def inspect_local(attempt_id):
        with closing(store.db()) as db:
            row = db.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            event = store.latest(attempt_id, db)
        if row is None:
            return jsonify(error={"code": "not_found", "message": "Attempt not found."}), 404
        return jsonify(record=dict(row), event=event)

    @app.post("/internal/order/events")
    def replicate():
        if store.role != "secondary":
            raise Conflict("Only the secondary accepts events")
        store.peer_snapshot()
        event = request.get_json(silent=True)
        try:
            validate_event(event, store.errors)
        except (ValueError, TypeError):
            return jsonify(error={"code": "invalid_input", "message": "Invalid event."}), 400
        authoritative = store.remote("GET", "/events/" + str(event["sequence"]))
        if authoritative != event:
            raise Conflict("Event does not match primary journal")
        return jsonify(store.apply(event))

    @app.post("/internal/order/coordinate")
    def coordinate():
        if store.role != "primary":
            raise Conflict("Only the primary coordinates purchases")
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or set(data) != {"attempt_id", "book_id"}
                or not valid_id(data["attempt_id"]) or type(data["book_id"]) is not int
                or not 1 <= data["book_id"] <= 2**63 - 1):
            return jsonify(error={"code": "invalid_input", "message": "Invalid purchase."}), 400
        g.attempt_id = data["attempt_id"]
        return jsonify(store.purchase(data["attempt_id"], data["book_id"]))

    @app.post("/internal/order/attempts/<attempt_id>/recover")
    def recover(attempt_id):
        if not valid_id(attempt_id):
            return jsonify(error={"code": "invalid_input", "message": "Invalid attempt ID."}), 400
        g.attempt_id = attempt_id
        return jsonify(store.recover(attempt_id))

    return store
