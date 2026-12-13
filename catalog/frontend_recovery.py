"""Catalog-authorized Frontend admission, serialized with mutation coordination."""

import hashlib
import json
import os
from contextlib import closing

import requests
from flask import jsonify, request

from catalog.replication import ConsistencyError, OperationConflict


def install(app, store):
    token = os.environ.get("FRONTEND_RECOVERY_TOKEN")
    if not token:
        return
    if len(token) < 32 or token == store.token:
        raise ValueError("Frontend recovery requires a separate private credential")
    with closing(store.db()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS frontend_admissions (
            frontend_url TEXT PRIMARY KEY, ledger_id TEXT NOT NULL, incarnation TEXT NOT NULL,
            ticket TEXT NOT NULL, evidence TEXT, approved INTEGER NOT NULL DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS frontend_orphan_resolutions (
            frontend_url TEXT NOT NULL, operation_id TEXT NOT NULL, ledger_id TEXT NOT NULL,
            book_id INTEGER NOT NULL, PRIMARY KEY(frontend_url,operation_id))""")

    def frontend(method, url, suffix, payload=None):
        with requests.request(method, url + "/internal/frontend/recovery/" + suffix,
                              json=payload, headers={"X-Frontend-Token": token},
                              timeout=(2, 5), allow_redirects=False) as response:
            if response.status_code == 409:
                raise OperationConflict("Frontend incarnation or recovery state conflicts")
            if response.status_code != 200:
                raise ConsistencyError("Frontend recovery request not acknowledged")
            result = response.json()
        if not isinstance(result, dict):
            raise ConsistencyError("Malformed Frontend recovery response")
        return result

    def identity(data):
        if not isinstance(data, dict) or set(data) != {"frontend_url", "incarnation", "ledger_id", "ticket"}:
            raise OperationConflict("Invalid recovery identity")
        if data["frontend_url"] not in store.frontends:
            raise OperationConflict("Frontend is outside callback membership")
        for key in ("incarnation", "ledger_id", "ticket"):
            value = data[key]
            if not isinstance(value, str) or len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
                raise OperationConflict("Invalid incarnation, ledger or ticket")
        return data

    def check_state(data):
        state = frontend("GET", data["frontend_url"], "state")
        if any(state.get(key) != value for key, value in data.items()):
            raise OperationConflict("Frontend has restarted or registration is obsolete")
        return state

    def operations():
        with closing(store.db()) as db:
            ids = [row[0] for row in db.execute("SELECT operation_id FROM rest_operations ORDER BY sequence")]
        return [store.operation(op) for op in ids]

    def bind(data):
        with closing(store.db()) as db, db:
            previous = db.execute("SELECT ledger_id FROM frontend_admissions WHERE frontend_url=?",
                                  (data["frontend_url"],)).fetchone()
            if previous and previous[0] != data["ledger_id"]:
                raise OperationConflict("Invalidation ledger was replaced; offline reconciliation required")
            db.execute("""INSERT INTO frontend_admissions
                (frontend_url,ledger_id,incarnation,ticket) VALUES (?,?,?,?)
                ON CONFLICT(frontend_url) DO UPDATE SET incarnation=excluded.incarnation,
                ticket=excluded.ticket,evidence=NULL,approved=0""",
                       tuple(data[k] for k in ("frontend_url", "ledger_id", "incarnation", "ticket")))

    def acquire():
        if store.role != "primary":
            raise OperationConflict("Only the Catalog primary authorizes recovery")
        if not store.lock.acquire(blocking=False):
            raise ConsistencyError("Catalog coordinator is busy")

    @app.post("/internal/catalog/frontends/register")
    def register():
        data = identity(request.get_json(silent=True))
        acquire()
        try:
            check_state(data)
            bind(data)
            store.peer_snapshot()  # Checks pinned peer identity and availability.
            local = operations()
            remote = store.remote("GET", "/operations").get("operations")
            if not isinstance(remote, list):
                raise ConsistencyError("Missing secondary journal evidence")
            peer_ops = {op["envelope"]["operation_id"]: op for op in remote}
            local_ids = {op["envelope"]["operation_id"] for op in local}
            if set(peer_ops) - local_ids:
                raise ConsistencyError("Secondary contains unknown operations")
            unresolved = False
            for operation in local:
                env = operation["envelope"]
                op_id, book = env["operation_id"], env["command"]["book_id"]
                peer_op = peer_ops.get(op_id)
                if peer_op and peer_op["envelope"] != env:
                    raise ConsistencyError("Durable journal envelopes disagree")
                begin = store.notify_frontend(data["frontend_url"], book, op_id)
                if operation["state"] in ("prepared", "committed", "applied") and begin not in ("pending", "failed"):
                    raise ConsistencyError("Frontend terminal state contradicts unresolved Catalog journal")
                if operation["state"] == "prepared":
                    unresolved = True
                elif operation["state"] != "done":
                    # Replay an existing durable commit decision, never the business delta.
                    store.finish(op_id)
                else:
                    if not peer_op or peer_op["state"] != "done":
                        raise ConsistencyError("Completed primary operation lacks completed peer receipt")
                    store.notify_frontend(data["frontend_url"], book, op_id,
                                          "synchronized" if env["status"] == 200 else "rolled_back")
            if unresolved:
                raise ConsistencyError("Prepared operation requires explicit Catalog recovery")
            local = operations()
            peer = store.remote("GET", "/operations").get("operations")
            view = store.agreement()
            if peer != local or any(op["state"] != "done" for op in local):
                raise ConsistencyError("Catalog journals are not fully reconciled")
            state = check_state(data)
            if any(op["status"] in ("pending", "failed") for op in state["operations"]):
                raise ConsistencyError("Unknown invalidations require explicit reconciliation")
            evidence = hashlib.sha256(json.dumps(
                dict(books=view["books"], operations=local, membership=store.identity()),
                sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            with closing(store.db()) as db, db:
                db.execute("UPDATE frontend_admissions SET approved=1,evidence=? "
                           "WHERE frontend_url=? AND incarnation=? AND ticket=?",
                           (evidence, data["frontend_url"], data["incarnation"], data["ticket"]))
            frontend("POST", data["frontend_url"], "activate", data)
            return jsonify(identity=data, evidence=evidence)
        finally:
            store.lock.release()

    @app.post("/internal/catalog/frontends/grant")
    def grant():
        data = identity(request.get_json(silent=True))
        if store.role != "primary":
            raise OperationConflict("Only the primary grants admission")
        with closing(store.db()) as db:
            row = db.execute("SELECT * FROM frontend_admissions WHERE frontend_url=?",
                             (data["frontend_url"],)).fetchone()
        if not row or not row["approved"] or any(row[k] != v for k, v in data.items()):
            raise OperationConflict("No approved grant for this incarnation")
        store.agreement()
        return jsonify(identity=data, evidence=row["evidence"])

    @app.post("/internal/catalog/frontends/resolve-orphan")
    def resolve_orphan():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) != {
                "frontend_url", "incarnation", "ledger_id", "ticket", "operation_id"}:
            raise OperationConflict("Invalid orphan resolution")
        data = identity({k: payload[k] for k in ("frontend_url", "incarnation", "ledger_id", "ticket")})
        operation_id = payload["operation_id"]
        acquire()
        try:
            state = check_state(data)
            bind(data)
            store.agreement()
            local = operations()
            peer = store.remote("GET", "/operations").get("operations")
            if local != peer or any(op["state"] != "done" for op in local):
                raise ConsistencyError("Cannot prove absence of a partial mutation")
            if any(op["envelope"]["operation_id"] == operation_id for op in local):
                raise OperationConflict("Journaled operations require Catalog recovery")
            orphan = next((op for op in state["operations"] if op["operation_id"] == operation_id), None)
            if orphan is None:
                raise OperationConflict("Unknown invalidation")
            if orphan["status"] not in ("pending", "failed", "rolled_back"):
                raise OperationConflict("Orphan already completed with another outcome")
            with closing(store.db()) as db, db:
                db.execute("INSERT INTO frontend_orphan_resolutions VALUES (?,?,?,?) "
                           "ON CONFLICT(frontend_url,operation_id) DO NOTHING",
                           (data["frontend_url"], operation_id, data["ledger_id"], orphan["book_id"]))
            store.notify_frontend(data["frontend_url"], orphan["book_id"], operation_id, "rolled_back")
            return jsonify(operation_id=operation_id, outcome="rolled_back")
        finally:
            store.lock.release()
