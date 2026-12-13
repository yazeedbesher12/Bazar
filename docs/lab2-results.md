# Final independent REST performance evaluation

Architecture: independent Catalog and Order SQLite databases synchronized over authenticated HTTP REST, fixed primaries and durable Frontend recovery. This is the final Lab 2 deployment. The measurements below are actual Docker HTTP requests on one host, not multi-machine results.

The successful run recorded 4,800 timed requests, zero HTTP failures and zero correctness failures. There are 300 samples in each of sixteen mode/phase groups. Three alternating rounds use 100 timed repetitions and ten excluded warmups per phase, with an identical four-book working set and both modes on the same backend pair.

| Phase | Enabled mean ms | Disabled mean ms | Enabled latency reduction % |
| --- | ---: | ---: | ---: |
| Lookup workload | 14.196 | 27.765 | 48.87 |
| Repeated lookup | 15.623 | 28.168 | 44.54 |
| Forced miss / explicit invalidation | 25.532 | 25.833 | 1.16 |
| First lookup after actual update | 24.710 | 26.393 | 6.38 |
| Purchase | 684.195 | 613.541 | -11.52 |
| Synchronized update | 261.074 | 255.347 | -2.24 |
| Protocol begin | 23.400 | 24.029 | 2.62 |
| Protocol complete | 22.766 | 23.036 | 1.17 |

Reduction = (disabled mean - enabled mean) / disabled mean * 100. Negative values mean enabled was slower. Full medians, sample SDs, nearest-rank p95 values, sample counts, failure counts and observed hit ratios are in the [sixteen-group table](lab2-results/rest-replicated-run/results.md) and [summary CSV](lab2-results/rest-replicated-run/summary.csv). [Per-round statistics](lab2-results/rest-replicated-run/round-summary.csv) expose variation hidden by pooled means.

## Cache observations and cost interpretation

The warmed lookup workload was 48.87% faster with caching in this run. Enabled workload and repeated lookup phases each recorded 300 hits and zero misses. Forced and automatic post-update lookup phases each recorded 300 misses and zero hits. All 1,200 disabled lookup samples recorded zero cache hit/miss events. These are observed classifications from captured service logs, not assumed labels.

Enabled repeated-hit mean was 15.623 ms; a forced miss averaged 25.532 ms. The first read after a real automatically invalidated price update averaged 24.710 ms. A miss includes a Catalog request and peer consistency checks; its cost is greater than serving the process-local cache in the observed means.

No-op begin and complete averaged 23.400 and 22.766 ms in enabled mode; their paired request-duration sum averaged 46.167 ms. Book data is unchanged in this protocol experiment. REST Frontend ledger writes are included. This is neither pure network transport nor full replicated-update overhead.

The [derived protocol pairs](lab2-results/rest-replicated-run/protocol-pairs.csv) and [paired summary](lab2-results/rest-replicated-run/protocol-summary.csv) provide counts, mean, median, sample SD and p95 for the sum. There are 300 paired sums per mode; they reuse the original begin/complete timings and are not additional HTTP samples. Synchronized-update timing includes secondary forwarding when selected, durable Catalog protocol phases, local commits, callbacks to both Frontends and response transport. It cannot isolate pure replication overhead. Purchase processing bypasses the cache; mode differences are observational, not evidence that caching caused faster purchases. Fixed-primary forwarding and acknowledgement hops add work, but this experiment does not isolate their individual costs.

Purchase means by round were 580.862, 649.768, 821.956 ms enabled, versus 461.971, 686.790, 691.863 ms disabled. These changes coincided with increasing retained history and alternating mode order. Full-history comparison is part of the implementation, but its individual contribution is not isolated by this experiment.

## Consistency and actual execution evidence

There were 24 untimed history/readiness checkpoints. At each, Catalog books and versions, complete ordered journals, and Order attempts/events agreed; no pending or unknown attempts remained. Both Frontends remained admitted, without unresolved invalidation blocks. Every actual price update was followed by freshness checks on both Frontends. Each successful purchase was checked against expected stock and an identical receipt from both Orders.

The benchmark performed 660 purchases including 60 warmups. SQL records contained 1332 equal completed Catalog journals, 660 completed Order attempts and 1,980 equal Order events. Every attempt mapped to exactly one Catalog operation with delta -1, one quantity decrement and one version increment. Each of the six mode runs ended at 20 copies and 12.50. Initial, post-benchmark and post-test SQL snapshots are archived. No negative stock was observed.

The final suite ran 139 tests in 576.179 seconds: all passed, zero failed, zero skipped. All five opt-in tests executed on this Docker stack, checking actual replica routing, invalidation and concurrent purchases/lookups. The [Phase 4 fault campaign](lab2-rest-docker-verification.md) provides real Docker partial-write, outage, restart and lost-acknowledgement evidence; those historical archives remain unchanged.

## Comparison with historical shared-storage results

The old [4,800-sample shared-storage run](lab2-results/replicated-run/results.md) used the same external workload, rounds, repetitions and warmups. It used shared-file Catalog coordination, one shared Order ledger and non-durable Frontend tracking. The new run adds independent REST replication and durable invalidations, plus untimed journal checks. Hosts, scheduling, history lengths and run time differ. The following comparisons describe observations, not controlled causal effects or significance tests.

| Phase | Old enabled mean ms | REST enabled mean ms | REST change % | Old disabled mean ms | REST disabled mean ms | REST change % |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Lookup workload | 11.614 | 14.196 | 22.23 | 21.221 | 27.765 | 30.84 |
| Repeated lookup | 13.223 | 15.623 | 18.14 | 22.152 | 28.168 | 27.15 |
| Forced miss / explicit invalidation | 19.729 | 25.532 | 29.41 | 23.540 | 25.833 | 9.74 |
| First lookup after actual update | 19.568 | 24.710 | 26.28 | 22.298 | 26.393 | 18.36 |
| Purchase | 114.784 | 684.195 | 496.07 | 121.108 | 613.541 | 406.60 |
| Synchronized update | 89.662 | 261.074 | 191.18 | 81.970 | 255.347 | 211.51 |
| Protocol begin | 12.713 | 23.400 | 84.07 | 15.259 | 24.029 | 57.47 |
| Protocol complete | 13.915 | 22.766 | 63.61 | 15.505 | 23.036 | 48.57 |

Positive change in this comparison means REST was slower than the historical run. The old data are not measurements of the final architecture. The [host baseline](lab2-results/host-baseline/results.md) predates backend integration and includes its original stale-cache finding. All historical raw data, plots, Lab 1 evidence and earlier Docker archives retain their original hashes.

## Reproduction, plots and limitations

See [execution instructions](lab2-execution.md), [actual commands and versions](lab2-results/rest-replicated-run/commands-and-environment.md), [raw CSV](lab2-results/rest-replicated-run/measurements.csv), [configuration and metadata](lab2-results/rest-replicated-run/metadata.json), [consistency checks](lab2-results/rest-replicated-run/consistency.json), [independent numerical/graph audit](lab2-results/rest-replicated-run/data-audit.json), [client output](lab2-results/rest-replicated-run/sample-program-output.txt), and [sanitized evidence archive](lab2-results/rest-replicated-run/evidence.zip).

Six graphs are generated entirely from the raw data: workload lookup, hit versus forced miss, explicit/automatic post-invalidation reads, purchase, synchronized Catalog updates and no-op callback overhead. Synchronized updates have their own graph; the post-invalidation graph compares only reads. The initial combined update/read rendering and its audit are retained in the archive. Only presentation changed; raw samples and summary values were untouched. All final six reproduce byte for byte in the recorded client environment.

The workload is sequential and its working set fits the cache. Request latency excludes JSON decoding, correctness inspections and log draining, although those probes affect inter-request pacing and warm state. Histories accumulate rather than being reset between modes; Order full-history comparisons can grow more expensive over the run. Alternating order reduces some ordering bias but does not remove history, scheduler, storage or thermal effects. No throughput, statistical-significance or multi-machine-performance claim is supported. Writes require peers, primaries do not fail over automatically, and there is no cross-service distributed transaction. Actual separate-machine deployment remains unverified.
