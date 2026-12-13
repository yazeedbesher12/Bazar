"""Recompute a completed controlled run and reproduce its graphs without replacing it."""

import argparse
import csv
import hashlib
import json
import math
import statistics
import tempfile
from collections import defaultdict
from pathlib import Path

from tools.lab2.benchmark import plot_results


PHASES = {"lookup_workload", "lookup_repeat", "post_invalidation_lookup", "purchase",
          "synchronized_update", "automatic_post_update_lookup", "invalidation_begin", "invalidation_complete"}


def audit(directory):
    directory = Path(directory)
    metadata = json.loads((directory / "metadata.json").read_text())
    if metadata["status"] != "completed":
        raise ValueError("Cannot certify an incomplete or failed experiment")
    with (directory / "measurements.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    integer = ("round", "iteration", "status", "expected_status", "cache_hits", "cache_misses", "invalidations", "completions")
    for row in rows:
        for field in integer:
            row[field] = int(row[field])
        row["elapsed_ms"] = float(row["elapsed_ms"])
        if not math.isfinite(row["elapsed_ms"]) or row["elapsed_ms"] < 0:
            raise ValueError("Invalid latency")
    groups = defaultdict(list)
    keys = set()
    for row in rows:
        key = row["mode"], row["phase"], row["round"], row["iteration"]
        if key in keys:
            raise ValueError("Duplicate timed request identity")
        keys.add(key)
        groups[row["mode"], row["phase"]].append(row)
    expected = {(m, p, r, i) for m in ("enabled", "disabled") for p in PHASES
                for r in range(metadata["rounds"]) for i in range(metadata["repetitions_per_round"])}
    if keys != expected:
        raise ValueError("Missing or unexpected timed request identities")
    with (directory / "summary.csv").open(newline="") as stream:
        saved = {(r["mode"], r["phase"]): r for r in csv.DictReader(stream)}
    if set(saved) != set(groups):
        raise ValueError("Summary groups disagree with raw data")
    means = {}
    failures = 0
    for key, samples in groups.items():
        good = [r for r in samples if r["status"] == r["expected_status"]]
        times = sorted(r["elapsed_ms"] for r in good)
        failure_count = len(samples) - len(good)
        failures += failure_count
        computed = dict(samples=len(good), failures=failure_count, mean_ms=statistics.mean(times),
                        p50_ms=statistics.median(times), stdev_ms=statistics.stdev(times),
                        p95_ms=times[math.ceil(.95 * len(times)) - 1],
                        hit_ratio_pct=100 * sum(r["cache_hits"] for r in good) / len(good))
        for field, value in computed.items():
            if not math.isclose(float(saved[key][field]), value, rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError("Stored statistic disagrees: " + str((key, field)))
        means[key] = computed["mean_ms"]
        if key[1] in ("lookup_workload", "lookup_repeat", "post_invalidation_lookup", "automatic_post_update_lookup"):
            for row in good:
                if key[0] == "disabled" and row["cache_hits"] + row["cache_misses"]:
                    raise ValueError("Cache events in disabled mode")
                if key[0] == "enabled":
                    hit = key[1] in ("lookup_workload", "lookup_repeat")
                    if (row["cache_hits"], row["cache_misses"]) != ((1, 0) if hit else (0, 1)):
                        raise ValueError("Unexpected observed cache classification")
    graph_hashes = {}
    with tempfile.TemporaryDirectory(prefix="bazar-graph-audit-") as work:
        plot_results(Path(work), means, rows, metadata["scope"])
        generated = list(Path(work).glob("*.png"))
        if len(generated) != 6 or {p.name for p in directory.glob("*.png")} != {p.name for p in generated}:
            raise ValueError("Unexpected graph inventory")
        for graph in generated:
            digest = hashlib.sha256(graph.read_bytes()).hexdigest()
            if hashlib.sha256((directory / graph.name).read_bytes()).hexdigest() != digest:
                raise ValueError("Graph does not reproduce: " + graph.name)
            graph_hashes[graph.name] = digest
    return dict(scope=metadata["scope"], samples=len(rows), groups=len(groups), failures=failures,
                statistics="mean, median, sample SD, nearest-rank p95, counts and hit ratios independently recomputed",
                graphs=graph_hashes, enabled_latency_reduction_pct={
                    phase: 100 * (means["disabled", phase] - means["enabled", phase]) / means["disabled", phase]
                    for phase in sorted(PHASES)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(audit(args.directory), indent=2) + "\n"
    if args.output:
        with args.output.open("x") as stream:
            stream.write(result)
    print(result)


if __name__ == "__main__":
    main()
