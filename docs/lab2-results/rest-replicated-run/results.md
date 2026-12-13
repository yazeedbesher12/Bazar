# Measured Lab 2 results

Scope: **independent-rest-replicated-docker**.

Real HTTP measurements. The scope above identifies the deployment. Synchronized update
samples include callbacks, transaction and response transport. Callback-only samples
measure a separate protocol experiment. Purchase differences are observational.

| Mode | Phase | Successful samples | Failures | Mean ms | Median ms | SD ms | p95 ms | Cache hit % |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| disabled | automatic_post_update_lookup | 300 | 0 | 26.3930 | 22.1440 | 10.2007 | 43.2060 | 0.00 |
| disabled | invalidation_begin | 300 | 0 | 24.0294 | 20.3743 | 10.3547 | 43.5809 | 0.00 |
| disabled | invalidation_complete | 300 | 0 | 23.0359 | 18.8206 | 10.1279 | 43.1537 | 0.00 |
| disabled | lookup_repeat | 300 | 0 | 28.1676 | 26.6058 | 10.0873 | 47.6947 | 0.00 |
| disabled | lookup_workload | 300 | 0 | 27.7649 | 25.6206 | 9.8617 | 46.6956 | 0.00 |
| disabled | post_invalidation_lookup | 300 | 0 | 25.8328 | 22.9852 | 9.5359 | 45.0933 | 0.00 |
| disabled | purchase | 300 | 0 | 613.5411 | 634.0556 | 133.3544 | 816.3123 | 0.00 |
| disabled | synchronized_update | 300 | 0 | 255.3469 | 248.6401 | 37.2937 | 322.9598 | 0.00 |
| enabled | automatic_post_update_lookup | 300 | 0 | 24.7097 | 21.1429 | 10.2729 | 43.9490 | 0.00 |
| enabled | invalidation_begin | 300 | 0 | 23.4005 | 19.4287 | 10.1969 | 43.1579 | 0.00 |
| enabled | invalidation_complete | 300 | 0 | 22.7661 | 18.5029 | 10.1671 | 42.8097 | 0.00 |
| enabled | lookup_repeat | 300 | 0 | 15.6225 | 10.1124 | 9.7388 | 33.2088 | 100.00 |
| enabled | lookup_workload | 300 | 0 | 14.1964 | 9.0494 | 9.5404 | 32.5935 | 100.00 |
| enabled | post_invalidation_lookup | 300 | 0 | 25.5320 | 22.0472 | 10.1023 | 43.9499 | 0.00 |
| enabled | purchase | 300 | 0 | 684.1952 | 672.0531 | 138.1987 | 901.3247 | 0.00 |
| enabled | synchronized_update | 300 | 0 | 261.0736 | 259.7114 | 42.1641 | 336.8709 | 0.00 |

| Comparison | Observed latency reduction in enabled mode |
| --- | ---: |
| lookup_workload | 48.87% |
| purchase | -11.52% |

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
protocol requests against already consistent data. Their sum excludes Catalog
book write/synchronization time and includes durable Frontend ledger writes when
recovery is enabled; do not call it pure transport or full replicated-update overhead.

Raw samples: [measurements.csv](measurements.csv). Summary: [summary.csv](summary.csv).
Run settings, fixture snapshots, platform and failure state: [metadata.json](metadata.json).
Actual CLI/protocol sample: [sample-program-output.txt](sample-program-output.txt).

## Figures

![Lookup workload](lookup-comparison.png)

![Observed hit versus forced miss](hit-vs-miss.png)

![Explicit and automatic post-invalidation reads](post-invalidation.png)

![Purchase latency](purchase-comparison.png)

![Synchronized Catalog updates](automatic-consistency.png)

![No-op callback durations](consistency-overhead.png)
