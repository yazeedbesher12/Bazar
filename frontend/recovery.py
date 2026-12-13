"""Durable invalidation IDs and incarnation-bound read admission."""

import hmac
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import requests
from flask import jsonify, request


class Ledger:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.owner = open(str(self.path) + ".process-lock", "a+b")
        self.owner.write(b"0")
        self.owner.flush()
        self.owner.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(self.owner.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(self.db()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS identity (ledger_id TEXT PRIMARY KEY)")
            if not db.execute("SELECT ledger_id FROM identity").fetchone():
                db.execute("INSERT INTO identity VALUES (?)", (uuid4().hex,))
            self.identity = db.execute("SELECT ledger_id FROM identity").fetchone()[0]
            db.execute("""CREATE TABLE IF NOT EXISTS invalidations (
                operation_id TEXT PRIMARY KEY, book_id INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','failed','synchronized','rolled_back')))""")

    def db(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def load(self):
        with closing(self.db()) as db:
            return list(db.execute("SELECT operation_id,book_id,status FROM invalidations ORDER BY operation_id"))

    def record(self, book, operation, status):
        with closing(self.db()) as db, db:
            db.execute("INSERT INTO invalidations VALUES (?,?,?) ON CONFLICT(operation_id) "
                       "DO UPDATE SET status=excluded.status", (operation, book, status))


class Admission:
    def __init__(self, app, cache, ledger):
        self.cache = cache
        self.ledger = ledger
        self.incarnation = uuid4().hex
        self.ticket = None
        self.state = "blocked"
        protect = os.environ.get("FRONTEND_RECOVERY_PROTECT_ALL", "false").lower()
        if protect not in ("true", "false"):
            raise ValueError("FRONTEND_RECOVERY_PROTECT_ALL must be true or false")
        self.protect_all = protect == "true"
        self.url = os.environ["FRONTEND_SELF_URL"].rstrip("/")
        self.coordinator = os.environ["FRONTEND_CATALOG_PRIMARY_URL"].rstrip("/")
        self.catalog_token = os.environ["FRONTEND_CATALOG_REPLICATION_TOKEN"]
        self.token = os.environ["FRONTEND_RECOVERY_TOKEN"]
        if min(len(self.token), len(self.catalog_token)) < 32 or self.token == self.catalog_token:
            raise ValueError("Frontend recovery requires separate private credentials")
        self.app = app

    def identity(self):
        return dict(frontend_url=self.url, incarnation=self.incarnation,
                    ledger_id=self.ledger.identity, ticket=self.ticket)

    def snapshot(self):
        with self.cache._lock:
            return dict(self.identity(), state=self.state,
                        operations=[dict(operation_id=op, book_id=book, status=status)
                                    for op, (book, status) in sorted(self.cache._operations.items())])

    def register(self):
        with self.cache._lock:
            if self.state == "ready":
                return self.identity()
            if self.state == "registering":
                raise ValueError("Registration already in progress")
            self.state = "registering"
            self.ticket = uuid4().hex
            self.cache._entries.clear()
            for book in self.cache._generations:
                self.cache._generations[book] += 1
            identity = self.identity()
        try:
            with requests.post(self.coordinator + "/internal/catalog/frontends/register",
                               json=identity, headers={"X-Catalog-Token": self.catalog_token},
                               timeout=(2, 30), allow_redirects=False) as r:
                if r.status_code != 200:
                    raise requests.RequestException("Coordinator did not authorize admission")
            with self.cache._lock:
                if self.state != "ready":
                    raise requests.RequestException("Activation acknowledgement missing")
            return identity
        except requests.RequestException:
            with self.cache._lock:
                # An activation may have succeeded despite a lost register response.
                if self.state != "ready" and self.ticket == identity["ticket"]:
                    self.state = "blocked"
            raise

    def activate(self, data):
        with self.cache._lock:
            if data != self.identity() or self.state not in ("registering", "ready"):
                raise ValueError("Activation is for another incarnation or registration")
        # Verify the grant directly. No cache lock spans this network request.
        with requests.post(self.coordinator + "/internal/catalog/frontends/grant", json=data,
                           headers={"X-Catalog-Token": self.catalog_token},
                           timeout=(2, 3), allow_redirects=False) as r:
            if r.status_code != 200 or r.json().get("identity") != data:
                raise requests.RequestException("No matching durable coordinator grant")
        with self.cache._lock:
            if data != self.identity() or self.state not in ("registering", "ready"):
                raise ValueError("Activation became obsolete")
            if self.cache._pending:
                raise ValueError("Unresolved invalidations still block admission")
            self.state = "ready"


def enabled():
    value = os.environ.get("FRONTEND_RECOVERY_ENABLED", "false").lower()
    if value not in ("true", "false"):
        raise ValueError("FRONTEND_RECOVERY_ENABLED must be true or false")
    return value == "true"


def install(app, cache, ledger):
    admission = Admission(app, cache, ledger)
    cache.admission = admission

    @app.before_request
    def authenticate():
        if (request.path.startswith("/internal/frontend/recovery")
                or request.path.startswith("/cache/updates/")):
            if not hmac.compare_digest(request.headers.get("X-Frontend-Token", ""), admission.token):
                return jsonify(error={"code": "http_error", "message": "Internal access denied."}), 403

    @app.get("/ready")
    def ready():
        value = admission.snapshot()
        return jsonify(ready=value["state"] == "ready", incarnation=value["incarnation"]), (
            200 if value["state"] == "ready" else 503)

    @app.get("/internal/frontend/recovery/state")
    def state():
        return jsonify(admission.snapshot())

    @app.post("/internal/frontend/recovery/register")
    def register():
        try:
            admission.register()
            return jsonify(admission.snapshot())
        except ValueError:
            return jsonify(error={"code": "update_conflict", "message": "Registration conflict."}), 409
        except (requests.RequestException, sqlite3.Error):
            return jsonify(error={"code": "consistency_unavailable", "message": "Recovery incomplete."}), 503

    @app.post("/internal/frontend/recovery/activate")
    def activate():
        try:
            admission.activate(request.get_json(silent=True))
            return jsonify(admission.snapshot())
        except ValueError:
            return jsonify(error={"code": "update_conflict", "message": "Obsolete activation or pending update."}), 409
        except requests.RequestException:
            return jsonify(error={"code": "consistency_unavailable", "message": "Grant unavailable."}), 503

    @app.errorhandler(sqlite3.Error)
    def persistence_error(error):
        # No durable acknowledgement means no permission for a Catalog mutation.
        return jsonify(error={"code": "consistency_unavailable", "message": "Invalidation ledger unavailable."}), 503

    return admission
