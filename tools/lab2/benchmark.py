"""Real-HTTP Lab 2 measurements. Run with --host or an explicit disposable config."""

import argparse
import json
import platform
import statistics
import subprocess
import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from tools.lab2.experiments import Probe, summarize, validate_config, write_csv
from tools.lab2.host_fixture import ROOT, host_fixture


def mode_workload(probe, repetitions, warmup, automatic_invalidation, checks=None):
    stock = repetitions + warmup + 20
    probe.reset_book(1, stock, 12.5)
    initial = [probe.books(book_id) for book_id in range(1, 5)]
    for book_id in range(1, 5):
        probe.invalidate(book_id)
    def checkpoint(phase):
        if checks:
            checks.checkpoint(f"round-{probe.round}-{probe.mode}-{phase}")

    checkpoint("start")

    def measured(phase, index):
        return {"phase": phase if index >= warmup else None, "iteration": index - warmup}

    for index in range(warmup + repetitions):
        probe.front("GET", f"/info/{index % 4 + 1}", **measured("lookup_workload", index))
    probe.front("GET", "/info/1")
    for index in range(warmup + repetitions):
        probe.front("GET", "/info/1", **measured("lookup_repeat", index))
    for index in range(warmup + repetitions):
        probe.invalidate(1, iteration=index - warmup, measured=index >= warmup)
        probe.front("GET", "/info/1", **measured("post_invalidation_lookup", index))
    checkpoint("lookups")
    if automatic_invalidation:
        for index in range(warmup + repetitions):
            before = probe.books(1)
            price = 12.51 if index % 2 == 0 else 12.50
            updated = probe.call("PATCH", probe.settings["catalog_urls"][index % 2], "/update/1",
                                 payload={"price": price}, **measured("synchronized_update", index))
            if updated != probe.books(1) or updated["quantity"] != before["quantity"]:
                raise RuntimeError("Update replicas disagree")
            fresh = probe.front("GET", "/info/1", **measured("automatic_post_update_lookup", index))
            if fresh != updated:
                raise RuntimeError("Stale first lookup after automatic update")
            for settings_url in probe.settings.get("verification_frontends", []):
                if probe.call("GET", settings_url, "/info/1") != updated:
                    raise RuntimeError("Peer Frontend stale")
        probe.call("PATCH", probe.settings["catalog_urls"][0], "/update/1", payload={"price": 12.5})
    checkpoint("updates")
    for index in range(warmup + repetitions):
        receipt = probe.front("POST", "/purchase/1", expected=201, **measured("purchase", index))
        if automatic_invalidation:
            expected_quantity = stock - index - 1
            direct_purchase = probe.books(1)
            if direct_purchase["quantity"] != expected_quantity:
                raise RuntimeError("Purchase stock mismatch")
            for url in probe.settings["order_urls"]:
                if probe.call("GET", url, "/attempts/" + receipt["attempt_id"]) != receipt:
                    raise RuntimeError("Purchase attempt missing or inconsistent")
            if checks:
                checks.purchase(receipt)
        if index >= warmup and automatic_invalidation:
            row = probe.rows[-1]
            if row["invalidations"] < 1 or row["completions"] < 1:
                raise RuntimeError("Purchase did not trigger the configured automatic invalidation protocol")

    direct = probe.books(1)
    if direct["quantity"] != 20 or direct["price"] != 12.5:
        raise RuntimeError("Purchase workload did not produce the expected controlled final state")
    through_frontend = probe.front("GET", "/info/1")
    if automatic_invalidation and through_frontend != direct:
        raise RuntimeError("Frontend returned stale data after an integrated purchase")
    checkpoint("purchases")
    for row in probe.rows:
        if row["mode"] != probe.mode or row["round"] != probe.round or not row["phase"].startswith(("lookup", "post_", "automatic_post")):
            continue
        if probe.mode == "enabled" and row["cache_hits"] + row["cache_misses"] != 1:
            raise RuntimeError("Cannot verify cache classification from Frontend logs")
        if probe.mode == "disabled" and row["cache_hits"] + row["cache_misses"] != 0:
            raise RuntimeError("Disabled Frontend still reports cache activity")
        if probe.mode == "enabled" and row["phase"] == "lookup_repeat" and row["cache_hits"] != 1:
            raise RuntimeError("Repeated lookup was not a cache hit")
        if probe.mode == "enabled" and row["phase"] in ("post_invalidation_lookup", "automatic_post_update_lookup") and row["cache_misses"] != 1:
            raise RuntimeError("First post-invalidation lookup was not a cache miss")
    return {"mode": probe.mode, "round": probe.round, "initial_books": initial,
            "final_catalog_book": direct, "final_frontend_book": through_frontend,
            "frontend_matches_catalog_after_purchases": through_frontend == direct}


def write_report(output, rows, metadata):
    summaries = summarize(rows)
    write_csv(output / "summary.csv", summaries)
    means = {(row["mode"], row["phase"]): row["mean_ms"] for row in summaries}
    lines = ["# Measured Lab 2 results", "", f"Scope: **{metadata['scope']}**.", "",
             "Real HTTP measurements. The scope above identifies the deployment. Synchronized update",
             "samples include callbacks, transaction and response transport. Callback-only samples",
             "measure a separate protocol experiment. Purchase differences are observational.", "",
             "| Mode | Phase | Successful samples | Failures | Mean ms | Median ms | SD ms | p95 ms | Cache hit % |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for row in summaries:
        lines.append(f"| {row['mode']} | {row['phase']} | {row['samples']} | {row['failures']} | "
                     f"{row['mean_ms']:.4f} | {row['p50_ms']:.4f} | {row['stdev_ms']:.4f} | {row['p95_ms']:.4f} | {row['hit_ratio_pct']:.2f} |")
    lines += ["", "| Comparison | Observed latency reduction in enabled mode |", "| --- | ---: |"]
    for phase in ("lookup_workload", "purchase"):
        disabled, enabled = means["disabled", phase], means["enabled", phase]
        lines.append(f"| {phase} | {(disabled - enabled) / disabled * 100:.2f}% |")
    lines += ["", "Latency reduction = (disabled mean - enabled mean) / disabled mean * 100.",
              "Negative values mean the cached-mode run was slower. This is a small local",
              "experiment, not a significance claim or a production throughput estimate.", "",
              "Each round resets book 1 to the same price/stock through the public Catalog API.",
              "Modes use identical book-ID sequences, warmups, repetitions, and purchase counts.",
              "Round order alternates; warmup and fixture setup are excluded from CSV samples.",
              "Cache hit ratios use observed log events divided by successful lookup samples.",
              "Hit percentages on non-lookup phases have no cache interpretation.", "",
              "`lookup_repeat` in enabled mode measures hits; `post_invalidation_lookup` measures",
              "misses and first-read latency after explicit invalidation. Begin/complete are no-op",
              "protocol requests against already consistent book data. Their sum excludes Catalog",
              "book write/synchronization time and includes durable Frontend ledger writes when",
              "recovery is enabled; do not call it pure transport or full replicated-update overhead.", ""]
    if not metadata["automatic_invalidation"]:
        lines += ["**Backend integration pending:** current Catalog never sends the callbacks.",
                  "Purchase timings therefore exclude automatic invalidation and replication.",
                  "The enabled-mode post-purchase diagnostic can return stale stock; see",
                  "`metadata.json`. Manual invalidation is used only for explicit benchmark setup",
                  "and the no-op protocol experiment, not to mask this integration blocker.", ""]
    lines += ["Raw samples: [measurements.csv](measurements.csv). Summary: [summary.csv](summary.csv).",
              "Run settings, fixture snapshots, platform and failure state: [metadata.json](metadata.json).",
              "Actual CLI/protocol sample: [sample-program-output.txt](sample-program-output.txt).", ""]
    lines += ["## Figures", ""]
    figures = [("lookup-comparison.png", "Lookup workload"), ("hit-vs-miss.png", "Observed hit versus forced miss"),
               ("post-invalidation.png", "Post-invalidation reads"), ("purchase-comparison.png", "Purchase latency"),
               ("consistency-overhead.png", "No-op callback durations")]
    if metadata["automatic_invalidation"]:
        figures.append(("automatic-consistency.png", "Synchronized updates"))
    for filename, caption in figures:
        lines += [f"![{caption}]({filename})", ""]
    (output / "results.md").write_text("\n".join(lines), encoding="utf-8")
    plot_results(output, means, rows, metadata["scope"])


def plot_results(output, means, rows, scope):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    def chart(filename, title, labels, values):
        figure, axes = plt.subplots(figsize=(7.4, 4.8))
        figure.subplots_adjust(left=0.12, right=0.98, bottom=0.20, top=0.80)
        bars = axes.bar(labels, values, color=["#16796f", "#466caa", "#ad6735", "#8768a7"][:len(values)])
        axes.bar_label(bars, fmt="%.3f", padding=4)
        axes.set_ylabel("Mean response time (ms)")
        axes.set_ylim(0, max(values) * 1.25)
        axes.set_title(title + "\n" + scope, fontsize=12)
        axes.spines[["top", "right"]].set_visible(False)
        figure.text(0.5, 0.025, "Host baseline: no backend replication or automatic invalidation" if scope == "single-replica-host"
                    else "Controlled disposable deployment; see metadata.json", ha="center", fontsize=8)
        figure.savefig(output / filename, dpi=160)
        plt.close(figure)

    for filename, title, phase in (
            ("lookup-comparison.png", "Lookup workload: caching enabled vs disabled", "lookup_workload"),
            ("purchase-comparison.png", "Purchase response: caching enabled vs disabled", "purchase"),
            ("post-invalidation.png", "First lookup following explicit invalidation", "post_invalidation_lookup")):
        if phase == "post_invalidation_lookup" and scope == "independent-rest-replicated-docker":
            chart(filename, "First lookup after explicit or automatic invalidation",
                  ["Explicit enabled", "Explicit disabled", "Automatic enabled", "Automatic disabled"],
                  [means["enabled", phase], means["disabled", phase],
                   means["enabled", "automatic_post_update_lookup"], means["disabled", "automatic_post_update_lookup"]])
        else:
            chart(filename, title, ["Enabled", "Disabled"], [means["enabled", phase], means["disabled", phase]])
    chart("hit-vs-miss.png", "Observed cache hit vs forced cache miss", ["Hit", "Miss after invalidation"],
          [means["enabled", "lookup_repeat"], means["enabled", "post_invalidation_lookup"]])
    pairs = {}
    for row in rows:
        if row["mode"] == "enabled" and row["phase"] in ("invalidation_begin", "invalidation_complete"):
            key = row["round"], row["iteration"]
            pairs[key] = pairs.get(key, 0) + row["elapsed_ms"]
    chart("consistency-overhead.png", "No-op invalidation overhead (enabled Frontend)"
          if scope == "independent-rest-replicated-docker" else "No-op invalidation protocol request overhead",
          ["Begin", "Complete", "Begin + complete"],
          [means["enabled", "invalidation_begin"], means["enabled", "invalidation_complete"], statistics.mean(pairs.values())])

    if ("enabled", "synchronized_update") in means:
        if scope == "independent-rest-replicated-docker":
            chart("automatic-consistency.png", "Synchronized Catalog update latency", ["Enabled", "Disabled"],
                  [means["enabled", "synchronized_update"], means["disabled", "synchronized_update"]])
        else:
            chart("automatic-consistency.png", "Synchronized update and first automatic miss",
              ["Update enabled", "Update disabled", "First miss enabled", "First read disabled"],
              [means["enabled", "synchronized_update"], means["disabled", "synchronized_update"],
               means["enabled", "automatic_post_update_lookup"], means["disabled", "automatic_post_update_lookup"]])


def sample_program(config, output):
    settings = config["modes"]["enabled"]
    probe = Probe("enabled", settings)
    probe.invalidate(1)
    lines = [f"Scope: {config['scope']}; actual HTTP, no mocked responses.",
             f"Automatic backend invalidation configured: {config.get('automatic_invalidation', False)}.", ""]
    command = [sys.executable, str(ROOT / "client" / "client.py"),
               "--frontend-url", settings["frontend_url"], "info", "1"]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    lines += ["> client.py --frontend-url <isolated-frontend> info 1", result.stdout.strip(), ""]
    op = uuid4().hex
    for action, payload in (("begin", {"operation_id": op}),
                            ("complete", {"operation_id": op, "outcome": "rolled_back"})):
        path = f"/cache/updates/1/{action}"
        lines += [f"> POST {path}", json.dumps(payload), json.dumps(probe.front("POST", path, payload=payload), sort_keys=True)]
        if action == "begin":
            lines += ["> GET /info/1 (during update)", json.dumps(probe.front("GET", "/info/1", expected=503), sort_keys=True)]
    lines += ["> GET /info/1 (after safe rollback acknowledgement)", json.dumps(probe.front("GET", "/info/1"), sort_keys=True)]
    (output / "sample-program-output.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(config, output, repetitions, warmup, rounds):
    validate_config(config)
    output.mkdir(parents=True, exist_ok=True)
    if (output / "measurements.csv").exists():
        raise ValueError("Output already contains measurements; choose a new directory")
    if repetitions < 10 or warmup < 4 or rounds < 1:
        raise ValueError("Use at least 10 repetitions, 4 warmups and 1 round")
    rows = []
    metadata = {"scope": config["scope"], "automatic_invalidation": config.get("automatic_invalidation", False),
                "started_at_utc": datetime.now(timezone.utc).isoformat(), "python": sys.version,
                "platform": platform.platform(), "repetitions_per_round": repetitions,
                "dependencies": {package: version(package) for package in ("Flask", "Werkzeug", "requests", "matplotlib")},
                "warmups_per_phase": warmup, "rounds": rounds, "observations": [],
                "status": "running", "service_source_commit": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()}
    checks = None
    if config.get("rest_replication"):
        from tools.lab2.rest_checks import RestChecks
        checks = RestChecks(config, output)
        metadata["verification"] = "Untimed REST journal, version, attempt/event and readiness checks"
    try:
        for settings in config["modes"].values():
            probe = Probe("preflight", settings)
            for base, service in [(settings["frontend_url"], "frontend"),
                                  *[(url, "catalog") for url in settings["catalog_urls"]],
                                  *[(url, "order") for url in settings["order_urls"]]]:
                if probe.call("GET", base, "/health") != {"service": service, "status": "ok"}:
                    raise RuntimeError("Unexpected service health identity")
        for round_number in range(rounds):
            for mode in (("disabled", "enabled") if round_number % 2 == 0 else ("enabled", "disabled")):
                probe = Probe(mode, config["modes"][mode], rows)
                probe.round = round_number
                observation = mode_workload(probe, repetitions, warmup, metadata["automatic_invalidation"], checks)
                metadata["observations"].append(observation)
                print(f"Completed round {round_number + 1}/{rounds}: cache {mode}", flush=True)
            observations = metadata["observations"][-2:]
            if observations[0]["initial_books"] != observations[1]["initial_books"]:
                raise RuntimeError("Cache modes did not start with identical book records")
        sample_program(config, output)
        metadata["status"] = "completed"
    except Exception as error:
        metadata["status"] = "failed"
        metadata["error"] = str(error)
        raise
    finally:
        metadata["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        write_csv(output / "measurements.csv", rows)
        (output / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    write_report(output, rows, metadata)
    print(f"Saved {len(rows)} measured requests to {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--host", action="store_true", help="Use temporary single-replica host services")
    source.add_argument("--config", type=Path, help="JSON describing an exclusive disposable deployment")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=100)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    context = host_fixture() if args.host else nullcontext(json.loads(args.config.read_text()))
    with context as config:
        run(config, args.output, args.repetitions, args.warmup, args.rounds)


if __name__ == "__main__":
    main()
