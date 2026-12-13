# Measured Lab 2 results

Scope: **replicated-docker**.

Real HTTP measurements. The scope above identifies the deployment. Synchronized update
samples include callbacks, transaction and response transport. Callback-only samples
measure a separate protocol experiment. Purchase differences are observational.

| Mode | Phase | Successful samples | Failures | Mean ms | SD ms | p95 ms | Cache hit % |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| disabled | automatic_post_update_lookup | 300 | 0 | 22.2980 | 10.0549 | 42.2566 | 0.00 |
| disabled | invalidation_begin | 300 | 0 | 15.2593 | 7.5714 | 31.7081 | 0.00 |
| disabled | invalidation_complete | 300 | 0 | 15.5054 | 7.1006 | 29.9517 | 0.00 |
| disabled | lookup_repeat | 300 | 0 | 22.1523 | 9.0666 | 40.0213 | 0.00 |
| disabled | lookup_workload | 300 | 0 | 21.2209 | 9.2205 | 39.6200 | 0.00 |
| disabled | post_invalidation_lookup | 300 | 0 | 23.5399 | 8.9775 | 40.8716 | 0.00 |
| disabled | purchase | 300 | 0 | 121.1085 | 24.2963 | 168.9859 | 0.00 |
| disabled | synchronized_update | 300 | 0 | 81.9699 | 23.4825 | 124.8938 | 0.00 |
| enabled | automatic_post_update_lookup | 300 | 0 | 19.5678 | 9.1575 | 39.0803 | 0.00 |
| enabled | invalidation_begin | 300 | 0 | 12.7126 | 7.1546 | 27.8111 | 0.00 |
| enabled | invalidation_complete | 300 | 0 | 13.9148 | 8.7025 | 31.3285 | 0.00 |
| enabled | lookup_repeat | 300 | 0 | 13.2232 | 7.4156 | 29.1690 | 100.00 |
| enabled | lookup_workload | 300 | 0 | 11.6142 | 7.8459 | 29.7887 | 100.00 |
| enabled | post_invalidation_lookup | 300 | 0 | 19.7293 | 9.6585 | 37.6481 | 0.00 |
| enabled | purchase | 300 | 0 | 114.7845 | 24.7727 | 165.1798 | 0.00 |
| enabled | synchronized_update | 300 | 0 | 89.6617 | 29.2239 | 137.3596 | 0.00 |

| Comparison | Observed latency reduction in enabled mode |
| --- | ---: |
| lookup_workload | 45.27% |
| purchase | 5.22% |

Latency reduction = (disabled mean - enabled mean) / disabled mean * 100.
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

Raw samples: [measurements.csv](measurements.csv). Summary: [summary.csv](summary.csv).
Run settings, fixture snapshots, platform and failure state: [metadata.json](metadata.json).
Actual CLI/protocol sample: [sample-program-output.txt](sample-program-output.txt).
