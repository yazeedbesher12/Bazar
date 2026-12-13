"""Untimed, fail-closed consistency checks for an exclusively used REST fixture."""

import hashlib
import json
import os
from pathlib import Path

import requests


class RestChecks:
    def __init__(self, config, output):
        self.config = config
        self.settings = config["modes"]["enabled"]
        self.output = Path(output) / "consistency.json"
        self.records = []
        self.purchases = []

    def get(self, url, path, kind=None):
        headers = {}
        if kind:
            key = self.settings[kind + "_token_env"]
            token = os.environ.get(key)
            if not token:
                raise RuntimeError("Missing internal verification credential environment variable")
            headers["X-" + kind.title() + "-Token"] = token
        response = requests.get(url + path, headers=headers, timeout=(2, 30), allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError("REST consistency inspection failed: " + path)
        return response.json()

    def purchase(self, receipt):
        operation = self.get(self.settings["catalog_urls"][0],
                             "/internal/catalog/operations/" + receipt["attempt_id"], "catalog")
        envelope = operation["envelope"]
        if (operation["state"] != "done" or envelope["status"] != 200
                or envelope["command"] != {"book_id": receipt["book_id"], "delta": -1, "cents": None}
                or envelope["before"]["quantity"] - envelope["after"]["quantity"] != 1
                or envelope["after"]["version"] != envelope["before"]["version"] + 1):
            raise RuntimeError("Purchase lacks a single committed Catalog decrement")
        if receipt["attempt_id"] in self.purchases:
            raise RuntimeError("Benchmark generated a duplicate purchase attempt")
        self.purchases.append(receipt["attempt_id"])

    def checkpoint(self, label):
        catalogs = [self.get(u, "/internal/catalog/snapshot", "catalog")
                    for u in self.settings["catalog_urls"]]
        journals = [self.get(u, "/internal/catalog/operations", "catalog")["operations"]
                    for u in self.settings["catalog_urls"]]
        orders = [self.get(u, "/internal/order/snapshot", "order")
                  for u in self.settings["order_urls"]]
        if (catalogs[0]["books"] != catalogs[1]["books"]
                or catalogs[0]["sequence"] != catalogs[1]["sequence"]
                or any(c["blocked"] for c in catalogs) or journals[0] != journals[1]
                or any(o["state"] != "done" for o in journals[0])):
            raise RuntimeError("Catalog book/version/journal disagreement")
        if any(b["quantity"] < 0 for b in catalogs[0]["books"]):
            raise RuntimeError("Negative stock")
        if orders[0]["attempts"] != orders[1]["attempts"] or orders[0]["events"] != orders[1]["events"]:
            raise RuntimeError("Order attempt/event disagreement")
        if any(a["status"] in ("pending", "unknown") for a in orders[0]["attempts"]):
            raise RuntimeError("Unresolved Order attempt")
        by_id = {o["envelope"]["operation_id"]: o for o in journals[0]}
        for attempt in orders[0]["attempts"]:
            if attempt["status"] == "completed":
                env = by_id[attempt["attempt_id"]]["envelope"]
                if env["command"] != {"book_id": attempt["book_id"], "delta": -1, "cents": None} or env["status"] != 200:
                    raise RuntimeError("Completed Order has no matching Catalog operation")
        readiness = [self.get(s["frontend_url"], "/ready") for s in self.config["modes"].values()]
        frontend_states = [self.get(s["frontend_url"], "/internal/frontend/recovery/state", "frontend")
                           for s in self.config["modes"].values()]
        if any(f["state"] != "ready" or any(o["status"] in ("pending", "failed") for o in f["operations"])
               for f in frontend_states):
            raise RuntimeError("Frontend admission or invalidation remains unresolved")
        # Hash complete ordered histories; full local SQL snapshots are captured by the Docker driver.
        digest = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        record = dict(label=label, books=catalogs[0]["books"], catalog_operations=len(journals[0]),
                      catalog_journal_sha256=digest(journals[0]), order_attempts=len(orders[0]["attempts"]),
                      order_events=len(orders[0]["events"]), order_history_sha256=digest(orders[0]),
                      readiness=readiness, verified_benchmark_purchases=len(self.purchases))
        self.records.append(record)
        self.output.write_text(json.dumps(dict(checkpoints=self.records, purchase_ids=self.purchases), indent=2) + "\n")
        return record
