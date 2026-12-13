"""Shared experiment primitives. These tools only target disposable fixtures."""

import csv
import os
import statistics
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import requests


class ConfigurationError(ValueError):
    pass


def validate_config(config):
    if config.get("disposable") is not True:
        raise ConfigurationError("Experiments require disposable=true and exclusive access")
    modes = config.get("modes", {})
    if set(modes) != {"enabled", "disabled"}:
        raise ConfigurationError("Provide enabled and disabled modes")
    if modes["enabled"].get("frontend_url") == modes["disabled"].get("frontend_url"):
        raise ConfigurationError("Use separate Frontend instances for the cache modes")
    for mode in modes.values():
        if not mode.get("catalog_urls") or not mode.get("order_urls") or not mode.get("frontend_log"):
            raise ConfigurationError("Each mode needs Catalog/Order URLs and a readable Frontend log")
        for url in [mode.get("frontend_url", ""), *mode["catalog_urls"], *mode["order_urls"]]:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ConfigurationError("Use valid HTTP(S) service URLs")
    return config


def cache_events(text):
    return {"cache_hits": text.count("CACHE HIT book_id="),
            "cache_misses": text.count("CACHE MISS book_id="),
            "invalidations": text.count("CACHE INVALIDATION book_id="),
            "completions": text.count("UPDATE COMPLETE book_id=")}


def write_csv(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["mode"], row["phase"]].append(row)
    result = []
    for (mode, phase), samples in sorted(groups.items()):
        good = [row for row in samples if row["status"] == row["expected_status"]]
        durations = sorted(float(row["elapsed_ms"]) for row in good)
        result.append({"mode": mode, "phase": phase, "samples": len(good),
                       "failures": len(samples) - len(good),
                       "mean_ms": statistics.mean(durations) if durations else None,
                       "stdev_ms": statistics.stdev(durations) if len(durations) > 1 else 0,
                       "p50_ms": statistics.median(durations) if durations else None,
                       "p95_ms": durations[max(0, (95 * len(durations) + 99) // 100 - 1)] if durations else None,
                       "hit_ratio_pct": 100 * sum(row["cache_hits"] for row in good) / len(good) if good else None})
    return result


class Probe:
    """Measure real HTTP, recording cache evidence from an exclusive Frontend log."""

    def __init__(self, mode, settings, rows=None):
        self.mode = mode
        self.settings = settings
        self.rows = rows if rows is not None else []
        self.log = Path(settings["frontend_log"])
        self.round = 0

    def call(self, method, base, path, payload=None, expected=200, phase=None, iteration=0):
        headers = {}
        token_env = self.settings.get("frontend_token_env")
        if token_env and base == self.settings["frontend_url"] and path.startswith(("/cache/updates/", "/internal/frontend/")):
            token = os.environ.get(token_env)
            if not token:
                raise ConfigurationError("Missing Frontend credential environment variable")
            headers["X-Frontend-Token"] = token
        offset = self.log.stat().st_size
        start = time.perf_counter_ns()
        status = 0
        response = None
        capture_error = None
        try:
            response = requests.request(method, base.rstrip("/") + path, json=payload,
                                        timeout=(2, 60), allow_redirects=False, headers=headers)
            status = response.status_code
        finally:
            elapsed = (time.perf_counter_ns() - start) / 1_000_000
            text = self.log.read_bytes()[offset:].decode("utf-8", errors="replace")
            if self.settings.get("wait_for_access_log"):
                marker = f'"{method} {path} '
                if base != self.settings["frontend_url"]:
                    marker = f'"POST /cache/updates/{path.rsplit("/", 1)[-1]}/complete '
                if base == self.settings["frontend_url"] or method == "PATCH":
                    deadline = time.monotonic() + 2
                    while marker not in text and time.monotonic() < deadline:
                        time.sleep(0.005)
                        text = self.log.read_bytes()[offset:].decode("utf-8", errors="replace")
                    if marker not in text:
                        capture_error = RuntimeError("Timed out waiting for captured access log")
            evidence = cache_events(text)
            if phase is not None:
                self.rows.append({"mode": self.mode, "phase": phase, "round": self.round, "iteration": iteration,
                                  "method": method, "path": path, "status": status,
                                  "expected_status": expected, "elapsed_ms": round(elapsed, 6), **evidence})
        if capture_error:
            raise capture_error
        if status != expected:
            raise RuntimeError(f"{method} {path}: expected {expected}, received {status}: {response.text[:200]}")
        return response.json()

    def front(self, method, path, **kwargs):
        return self.call(method, self.settings["frontend_url"], path, **kwargs)

    def books(self, book_id):
        books = [self.call("GET", base, f"/info/{book_id}") for base in self.settings["catalog_urls"]]
        if any(book != books[0] for book in books):
            raise RuntimeError(f"Catalog replicas disagree for book {book_id}: {books}")
        return books[0]

    def invalidate(self, book_id, iteration=0, measured=False):
        op = uuid4().hex
        begin = self.front("POST", f"/cache/updates/{book_id}/begin", payload={"operation_id": op},
                           phase="invalidation_begin" if measured else None, iteration=iteration)
        if begin["status"] != "pending" or not begin["lookups_blocked"]:
            raise RuntimeError("Begin did not block lookups")
        complete = self.front("POST", f"/cache/updates/{book_id}/complete",
                              payload={"operation_id": op, "outcome": "synchronized"},
                              phase="invalidation_complete" if measured else None, iteration=iteration)
        if complete["lookups_blocked"]:
            raise RuntimeError("Fixture has unresolved updates; do not benchmark it")

    def reset_book(self, book_id, quantity, price):
        before = self.books(book_id)
        self.call("PATCH", self.settings["catalog_urls"][0], f"/update/{book_id}",
                  payload={"quantity_delta": quantity - before["quantity"], "price": price})
        after = self.books(book_id)
        if after["quantity"] != quantity or after["price"] != price:
            raise RuntimeError("Fixture reset failed")
        # Explicit benchmark setup, not evidence of automatic Catalog callbacks.
        self.invalidate(book_id)
