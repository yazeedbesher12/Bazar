"""Fixed-primary replication over HTTP. Each node opens only its local database."""

import hashlib
import hmac
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

import requests
from flask import g, jsonify, request

from catalog.replication import CatalogStore, ConsistencyError, OperationConflict, notify


STATES = ("prepared", "committed", "applied", "verified", "done")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def valid_id(value):
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


class RestCatalog:
    def __init__(self, app, seeds, frontends):
        self.app = app
        self.local = Path(app.config["CATALOG_DB_PATH"]).resolve()
        self.role = os.environ["CATALOG_REPLICA_ROLE"]
        self.node = os.environ["CATALOG_REPLICA_ID"]
        self.peer_id = os.environ["CATALOG_PEER_ID"]
        self.url = os.environ["CATALOG_SELF_URL"].rstrip("/")
        self.peer = os.environ["CATALOG_PEER_URL"].rstrip("/")
        self.epoch = os.environ["CATALOG_REPLICATION_EPOCH"]
        self.token = os.environ["CATALOG_REPLICATION_TOKEN"]
        self.frontends = frontends
        self.lock = Lock()
        if (self.role not in ("primary", "secondary") or self.node == self.peer_id
                or not self.node or not self.peer_id or not self.epoch or len(self.token) < 32
                or not frontends or self.url == self.peer):
            raise ValueError("Invalid REST Catalog membership")
        for url in (self.url, self.peer):
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.query or parsed.fragment:
                raise ValueError("Invalid Catalog URL")
        if os.environ.get("CATALOG_MIRROR_PATH") or os.environ.get("CATALOG_PRIMARY_PATH"):
            raise ValueError("REST Catalog accepts only its local CATALOG_DB_PATH")
        # Reuse the additive local seed migration, without a mirror or ATTACH.
        self.local.parent.mkdir(parents=True, exist_ok=True)
        self.acquire_process_lock()
        CatalogStore(self.local, None, None).initialize(seeds)
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            columns = {r["name"] for r in db.execute("PRAGMA table_info(books)")}
            if "version" not in columns:
                db.execute("ALTER TABLE books ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE TABLE IF NOT EXISTS rest_membership (identity TEXT NOT NULL)")
            identity = canonical(self.identity())
            old = db.execute("SELECT identity FROM rest_membership").fetchone()
            if old and old["identity"] != identity:
                raise ValueError("Stored membership differs; explicit offline migration required")
            if not old:
                db.execute("INSERT INTO rest_membership VALUES (?)", (identity,))
            db.execute("""CREATE TABLE IF NOT EXISTS rest_operations (
                operation_id TEXT PRIMARY KEY, sequence INTEGER NOT NULL UNIQUE,
                book_id INTEGER NOT NULL, fingerprint TEXT NOT NULL,
                envelope TEXT NOT NULL, state TEXT NOT NULL)""")

    def acquire_process_lock(self):
        # Keep the descriptor alive for the process lifetime. One worker per node.
        self.process_lock = open(str(self.local) + ".replica-lock", "a+b")
        self.process_lock.seek(0)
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
            raise ValueError("Another Catalog process already owns this local database")

    def identity(self):
        return dict(node=self.node, role=self.role, peer_id=self.peer_id,
                    url=self.url, peer=self.peer, epoch=self.epoch)

    def db(self):
        db = sqlite3.connect(self.local.as_uri() + "?mode=rw", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        return db

    def operation(self, operation_id, db=None):
        if db is None:
            with closing(self.db()) as connection:
                return self.operation(operation_id, connection)
        row = db.execute("SELECT * FROM rest_operations WHERE operation_id=?", (operation_id,)).fetchone()
        if row is None:
            return None
        return dict(envelope=json.loads(row["envelope"]), state=row["state"])

    def snapshot(self):
        with closing(self.db()) as db, db:
            db.execute("BEGIN")
            books = [dict(r) for r in db.execute("SELECT * FROM books ORDER BY id")]
            pending = [r[0] for r in db.execute(
                "SELECT book_id FROM rest_operations WHERE state NOT IN ('verified','done')")]
            sequence = db.execute("SELECT COALESCE(MAX(sequence),0) FROM rest_operations").fetchone()[0]
            return dict(identity=self.identity(), books=books, blocked=pending, sequence=sequence)

    def remote(self, method, path, payload=None):
        with requests.request(method, self.peer + "/internal/catalog" + path,
                              json=payload, headers={"X-Catalog-Token": self.token},
                              timeout=(2, 3), allow_redirects=False) as response:
            if response.status_code == 409:
                raise OperationConflict("Replica rejected a conflicting operation")
            if response.status_code != 200:
                raise ConsistencyError("Replica request failed with HTTP " + str(response.status_code))
            value = response.json()
        if not isinstance(value, dict):
            raise ConsistencyError("Invalid replica response")
        return value

    def peer_snapshot(self):
        value = self.remote("GET", "/snapshot")
        expected = dict(node=self.peer_id, role="secondary" if self.role == "primary" else "primary",
                        peer_id=self.node, url=self.peer, peer=self.url, epoch=self.epoch)
        if value.get("identity") != expected:
            raise ConsistencyError("Peer is not the configured opposite-role replica")
        return value

    def agreement(self, book_id=None):
        local = self.snapshot()
        peer = self.peer_snapshot()
        if local["books"] != peer.get("books") or local["sequence"] != peer.get("sequence"):
            raise ConsistencyError("Replica contents or sequence disagree")
        blocked = local["blocked"] + peer.get("blocked", [])
        if (book_id is None and blocked) or book_id in blocked:
            raise ConsistencyError("Replication unresolved")
        return local

    def read(self, book_id):
        # Capture and compare local/peer snapshots. Frontend generation guards
        # reject a read overtaken by begin while this HTTP call is in flight.
        view = self.agreement(book_id)
        return next((b for b in view["books"] if b["id"] == book_id), None)

    def prepare(self, envelope):
        validate_envelope(envelope)
        op = envelope["operation_id"]
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = self.operation(op, db)
            if old:
                if old["envelope"] != envelope:
                    raise OperationConflict("Operation envelope conflicts")
                return old
            if db.execute("SELECT 1 FROM rest_operations WHERE state!='done'").fetchone():
                raise ConsistencyError("An operation still needs recovery")
            sequence = db.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM rest_operations").fetchone()[0]
            if envelope["sequence"] != sequence:
                raise OperationConflict("Replication sequence gap")
            before = db.execute("SELECT * FROM books WHERE id=?", (envelope["command"]["book_id"],)).fetchone()
            if (dict(before) if before else None) != envelope["before"]:
                raise ConsistencyError("Expected book version or content differs")
            db.execute("INSERT INTO rest_operations VALUES (?,?,?,?,?,?)",
                       (op, sequence, envelope["command"]["book_id"], envelope["fingerprint"],
                        canonical(envelope), "prepared"))
        return self.operation(op)

    def advance(self, operation_id, action):
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = self.operation(operation_id, db)
            if old is None:
                raise OperationConflict("Unknown operation")
            current = STATES.index(old["state"])
            target = STATES.index(action)
            if target <= current:
                return old
            if target != current + 1:
                raise OperationConflict("Invalid operation transition")
            env = old["envelope"]
            if action == "applied" and env["status"] == 200:
                before, after = env["before"], env["after"]
                changed = db.execute(
                    "UPDATE books SET quantity=?,price_cents=?,version=? WHERE id=? AND version=? "
                    "AND quantity=? AND price_cents=? AND title=? AND topic=?",
                    (after["quantity"], after["price_cents"], after["version"], before["id"],
                     before["version"], before["quantity"], before["price_cents"], before["title"], before["topic"]))
                if changed.rowcount != 1:
                    raise ConsistencyError("Local apply precondition failed")
            db.execute("UPDATE rest_operations SET state=? WHERE operation_id=?", (action, operation_id))
        return self.operation(operation_id)

    def check_peer_operation(self, operation_id, envelope, minimum):
        result = self.remote("GET", "/operations/" + operation_id)
        if result.get("envelope") != envelope or result.get("state") not in STATES:
            raise ConsistencyError("Peer operation does not match")
        if STATES.index(result["state"]) < STATES.index(minimum):
            raise ConsistencyError("Peer operation has not reached " + minimum)
        return result

    def notify_frontend(self, url, book_id, operation_id, outcome=None):
        return notify(url, book_id, operation_id, outcome,
                      token=os.environ.get("FRONTEND_RECOVERY_TOKEN"))

    def execute(self, operation_id, command, serialize):
        if self.role == "secondary":
            # Keep canonical cents in transit. No redirects or automatic replay.
            return self.remote("POST", "/coordinate",
                               dict(operation_id=operation_id, command=command))
        if not self.lock.acquire(blocking=False):
            raise ConsistencyError("Coordinator busy; no mutation admitted")
        try:
            old = self.operation(operation_id)
            if old:
                if old["envelope"]["command"] != command:
                    raise OperationConflict("Operation ID belongs to another request")
                if old["state"] != "done":
                    raise ConsistencyError("Use explicit recovery for interrupted operation")
                self.agreement()
                self.check_peer_operation(operation_id, old["envelope"], "done")
                return result_of(old["envelope"])
            with closing(self.db()) as db:
                legacy = db.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
                if legacy:
                    if (legacy["book_id"], legacy["delta"], legacy["cents"]) != (
                            command["book_id"], command["delta"], command["cents"]):
                        raise OperationConflict("Operation ID belongs to a legacy mutation")
                    raise ConsistencyError("Legacy receipt needs explicit migration; mutation will not be replayed")
                if db.execute("SELECT 1 FROM rest_operations WHERE state!='done'").fetchone():
                    raise ConsistencyError("An operation still needs explicit recovery")
            # Detect conflicting roles and any preexisting mismatch before admitting a write.
            self.agreement()
            for url in self.frontends:
                if self.notify_frontend(url, command["book_id"], operation_id) not in ("pending", "failed"):
                    raise ConsistencyError("Terminal Frontend ID has no Catalog journal")
            view = self.snapshot()
            before = next((b for b in view["books"] if b["id"] == command["book_id"]), None)
            envelope = make_envelope(operation_id, view["sequence"] + 1, command, before, serialize)
            self.prepare(envelope)
            return self.finish(operation_id)
        finally:
            self.lock.release()

    def recover(self, operation_id):
        if self.role != "primary":
            raise OperationConflict("Recovery belongs to the fixed primary")
        if not self.lock.acquire(blocking=False):
            raise ConsistencyError("Coordinator busy; no mutation admitted")
        try:
            old = self.operation(operation_id)
            if old is None:
                raise OperationConflict("No durable operation to recover")
            self.peer_snapshot()
            # Re-establish blocks if the Frontend restarted. Never repeat the delta.
            for url in self.frontends:
                self.notify_frontend(url, old["envelope"]["command"]["book_id"], operation_id)
            return self.finish(operation_id)
        finally:
            self.lock.release()

    def finish(self, operation_id):
        envelope = self.operation(operation_id)["envelope"]
        self.remote("POST", "/prepare", envelope)
        self.check_peer_operation(operation_id, envelope, "prepared")
        # Commit decision is durable before either database applies book data.
        if self.operation(operation_id)["state"] == "prepared":
            self.advance(operation_id, "committed")
        self.remote("POST", "/operations/" + operation_id + "/committed")
        if self.operation(operation_id)["state"] == "committed":
            self.advance(operation_id, "applied")
        self.remote("POST", "/operations/" + operation_id + "/applied")
        self.check_peer_operation(operation_id, envelope, "applied")
        local, peer = self.snapshot(), self.peer_snapshot()
        if local["books"] != peer.get("books") or local["sequence"] != peer.get("sequence"):
            raise ConsistencyError("Post-apply replica agreement failed")
        self.remote("POST", "/operations/" + operation_id + "/verified")
        if self.operation(operation_id)["state"] == "applied":
            self.advance(operation_id, "verified")
        self.check_peer_operation(operation_id, envelope, "verified")
        for url in self.frontends:
            self.notify_frontend(url, envelope["command"]["book_id"], operation_id,
                   "synchronized" if envelope["status"] == 200 else "rolled_back")
        self.remote("POST", "/operations/" + operation_id + "/done")
        if self.operation(operation_id)["state"] == "verified":
            self.advance(operation_id, "done")
        self.check_peer_operation(operation_id, envelope, "done")
        return result_of(envelope)


def result_of(envelope):
    return dict(result=envelope["result"], status=envelope["status"],
                operation_id=envelope["operation_id"])


def make_envelope(operation_id, sequence, command, before, serialize):
    after = dict(before) if before else None
    if before is None:
        status, code, message = 404, "not_found", "Book not found."
    elif before["quantity"] + command["delta"] < 0:
        status, code, message = 409, "insufficient_stock", "Insufficient stock."
    elif before["quantity"] + command["delta"] > 2**63 - 1:
        status, code, message = 400, "invalid_input", "Resulting quantity exceeds the SQLite range."
    else:
        after["quantity"] += command["delta"]
        if command["cents"] is not None:
            after["price_cents"] = command["cents"]
        after["version"] += 1
        return dict(operation_id=operation_id, sequence=sequence, command=command,
                    fingerprint=digest(command), before=before, after=after, status=200, result=serialize(after))
    return dict(operation_id=operation_id, sequence=sequence, command=command,
                fingerprint=digest(command), before=before, after=after, status=status,
                result={"error": {"code": code, "message": message}})


def validate_command(command):
    if not isinstance(command, dict) or set(command) != {"book_id", "delta", "cents"}:
        raise ValueError("Invalid command")
    if type(command["book_id"]) is not int or not 1 <= command["book_id"] <= 2**63 - 1:
        raise ValueError("Invalid book ID")
    if type(command["delta"]) is not int or not -(2**63 - 1) <= command["delta"] <= 2**63 - 1:
        raise ValueError("Invalid delta")
    if command["cents"] is not None and (type(command["cents"]) is not int or not 0 <= command["cents"] <= 2**63 - 1):
        raise ValueError("Invalid cents")


def validate_envelope(envelope):
    if not isinstance(envelope, dict) or set(envelope) != {
            "operation_id", "sequence", "command", "fingerprint", "before", "after", "status", "result"}:
        raise ValueError("Invalid envelope")
    validate_command(envelope["command"])
    if not valid_id(envelope["operation_id"]) or type(envelope["sequence"]) is not int or envelope["sequence"] < 1:
        raise ValueError("Invalid operation identity")
    def serialize(book):
        return {k: book[k] for k in ("id", "title", "topic", "quantity")} | {"price": book["price_cents"] / 100}
    # Recompute all derived fields instead of trusting peer-supplied stock/results.
    before = envelope["before"]
    if before is not None:
        if not isinstance(before, dict) or set(before) != {"id", "title", "topic", "quantity", "price_cents", "version"}:
            raise ValueError("Invalid before record")
        if before["id"] != envelope["command"]["book_id"] or any(
                type(before[k]) is not int or not 0 <= before[k] <= 2**63 - 1
                for k in ("quantity", "price_cents", "version")):
            raise ValueError("Invalid book integers")
        if any(not isinstance(before[k], str) or not before[k].strip() for k in ("title", "topic")):
            raise ValueError("Invalid book text")
    expected = make_envelope(envelope["operation_id"], envelope["sequence"], envelope["command"], before, serialize)
    if canonical(expected) != canonical(envelope):
        raise OperationConflict("Noncanonical replication envelope")


def install(app, seeds, frontends, serialize):
    store = RestCatalog(app, seeds, frontends)

    @app.before_request
    def protect_internal():
        if request.path.startswith("/internal/catalog"):
            if not hmac.compare_digest(request.headers.get("X-Catalog-Token", ""), store.token):
                return jsonify(error={"code": "http_error", "message": "Internal access denied."}), 403

    @app.errorhandler(ConsistencyError)
    @app.errorhandler(sqlite3.Error)
    @app.errorhandler(requests.RequestException)
    def uncertain(error):
        app.logger.warning("REST Catalog uncertain: %s", error)
        response = jsonify(error={"code": "consistency_unavailable", "message": "Catalog replication unresolved."})
        operation_id = g.get("rest_operation_id", request.headers.get("Idempotency-Key"))
        if operation_id:
            response.headers["Idempotency-Key"] = operation_id
        return response, 503

    @app.errorhandler(OperationConflict)
    def conflict(error):
        return jsonify(error={"code": "update_conflict", "message": str(error)}), 409

    @app.get("/internal/catalog/snapshot")
    def snapshot():
        return jsonify(store.snapshot())

    @app.get("/internal/catalog/operations")
    def operations():
        with closing(store.db()) as db:
            ids = [r[0] for r in db.execute("SELECT operation_id FROM rest_operations ORDER BY sequence")]
        return jsonify(operations=[store.operation(op) for op in ids])

    @app.get("/internal/catalog/operations/<operation_id>")
    def inspect(operation_id):
        value = store.operation(operation_id)
        if value is None:
            return jsonify(error={"code": "update_not_found", "message": "Unknown Catalog operation."}), 404
        return jsonify(value)

    @app.post("/internal/catalog/coordinate")
    def coordinate():
        if store.role != "primary":
            raise OperationConflict("Only the primary coordinates writes")
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {"operation_id", "command"} or not valid_id(data["operation_id"]):
            return jsonify(error={"code": "invalid_input", "message": "Invalid coordinate request."}), 400
        try:
            validate_command(data["command"])
        except ValueError:
            return jsonify(error={"code": "invalid_input", "message": "Invalid command."}), 400
        g.rest_operation_id = data["operation_id"]
        return jsonify(store.execute(data["operation_id"], data["command"], serialize))

    @app.post("/internal/catalog/prepare")
    def prepare():
        if store.role != "secondary":
            raise OperationConflict("Only the secondary accepts replication")
        # A primary-primary misconfiguration cannot pass this handshake.
        store.peer_snapshot()
        try:
            envelope = request.get_json(silent=True)
            validate_envelope(envelope)
            primary = store.remote("GET", "/operations/" + envelope["operation_id"])
            if primary.get("envelope") != envelope:
                raise OperationConflict("Prepare does not match the primary journal")
            value = store.prepare(envelope)
        except ValueError:
            return jsonify(error={"code": "invalid_input", "message": "Invalid envelope."}), 400
        return jsonify(value)

    @app.post("/internal/catalog/operations/<operation_id>/<action>")
    def transition(operation_id, action):
        if store.role != "secondary" or action not in STATES[1:]:
            raise OperationConflict("Invalid replication target")
        # Fetch the decision from the pinned primary. A delayed request can never
        # manufacture a decision or release a block after an earlier phase.
        local = store.operation(operation_id)
        if local is None:
            raise OperationConflict("Unknown local operation")
        peer = store.peer_snapshot()
        authoritative = store.remote("GET", "/operations/" + operation_id)
        if authoritative.get("envelope") != local["envelope"]:
            raise OperationConflict("Primary journal does not match")
        required = {"committed": "committed", "applied": "applied",
                    "verified": "applied", "done": "verified"}[action]
        if authoritative.get("state") not in STATES or STATES.index(authoritative["state"]) < STATES.index(required):
            raise OperationConflict("Primary has no required durable decision")
        if action in ("verified", "done"):
            here = store.snapshot()
            if here["books"] != peer.get("books") or here["sequence"] != peer.get("sequence"):
                raise ConsistencyError("Cannot finalize disagreeing replicas")
        return jsonify(store.advance(operation_id, action))

    @app.post("/internal/catalog/operations/<operation_id>/recover")
    def recover(operation_id):
        # Flask prefers this static suffix over the generic action route.
        return jsonify(store.recover(operation_id))

    from catalog.frontend_recovery import install as install_frontend_recovery
    install_frontend_recovery(app, store)
    return store
