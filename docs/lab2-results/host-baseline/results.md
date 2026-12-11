# Measured Lab 2 results

Scope: **single-replica-host**.

These are real HTTP timings, not mocked measurements. Host baselines use unchanged
single-replica services with threaded Werkzeug in one Python process. They do not
measure Linux containers, backend replication, or automatic invalidation overhead.

| Mode | Phase | Successful samples | Failures | Mean ms | p95 ms | Cache hit % |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| disabled | invalidation_begin | 300 | 0 | 13.3793 | 24.7108 | 0.00 |
| disabled | invalidation_complete | 300 | 0 | 17.4779 | 25.9108 | 0.00 |
| disabled | lookup_repeat | 300 | 0 | 30.6395 | 46.2000 | 0.00 |
| disabled | lookup_workload | 300 | 0 | 28.6651 | 42.2906 | 0.00 |
| disabled | post_invalidation_lookup | 300 | 0 | 34.9590 | 52.6990 | 0.00 |
| disabled | purchase | 300 | 0 | 74.1587 | 107.9781 | 0.00 |
| enabled | invalidation_begin | 300 | 0 | 12.3084 | 24.7442 | 0.00 |
| enabled | invalidation_complete | 300 | 0 | 15.3393 | 27.2190 | 0.00 |
| enabled | lookup_repeat | 300 | 0 | 12.9071 | 27.6620 | 100.00 |
| enabled | lookup_workload | 300 | 0 | 14.3301 | 27.4743 | 100.00 |
| enabled | post_invalidation_lookup | 300 | 0 | 30.6988 | 52.2747 | 0.00 |
| enabled | purchase | 300 | 0 | 64.2619 | 101.2306 | 0.00 |

| Comparison | Improvement with caching |
| --- | ---: |
| lookup_workload | 50.01% |
| purchase | 13.35% |

Improvement = (disabled mean − enabled mean) / disabled mean × 100.
Negative values mean the cached-mode run was slower. This is a small local
experiment, not a significance claim or a production throughput estimate.

Each round resets book 1 to the same price/stock through the public Catalog API.
Modes use identical book-ID sequences, warmups, repetitions, and purchase counts.
Round order alternates; warmup and fixture setup are excluded from CSV samples.
Cache hit ratios use observed log events divided by successful lookup samples.
Hit percentages on non-lookup phases have no cache interpretation.

`lookup_repeat` in enabled mode measures hits; `post_invalidation_lookup` measures
misses and first-read latency after explicit invalidation. Begin/complete are no-op
protocol requests against already consistent data. Their sum excludes database
write/synchronization time; do not call it full replicated-update overhead.

**Backend integration pending:** current Catalog never sends the callbacks.
Purchase timings therefore exclude automatic invalidation and replication.
The enabled-mode post-purchase diagnostic can return stale stock; see
`metadata.json`. Manual invalidation is used only for explicit benchmark setup
and the no-op protocol experiment, not to mask this integration blocker.

Raw samples: [measurements.csv](measurements.csv). Summary: [summary.csv](summary.csv).
Run settings, fixture snapshots, platform and failure state: [metadata.json](metadata.json).
Actual CLI/protocol sample: [sample-program-output.txt](sample-program-output.txt).
