# Lab 2 experimental results and verification

## Available measurements

The checked-in [raw CSV](lab2-results/host-baseline/measurements.csv),
[summary CSV](lab2-results/host-baseline/summary.csv),
[generated tables](lab2-results/host-baseline/results.md), and
[metadata](lab2-results/host-baseline/metadata.json) come from actual loopback
HTTP to the existing services on Windows. They are **single-replica host
baselines**, not replicated Docker results. The run used three alternating rounds
with 100 measured repetitions per phase/mode/round and 10 excluded warmups:
3,600 measured requests, all with the expected HTTP status.
The measured host packages were Flask 3.1.3, Werkzeug 3.1.8, requests 2.31.0, and
Matplotlib 3.11.0; container pins were not used for this host baseline.

| Measurement | Cache enabled, mean ms | Cache disabled, mean ms |
| --- | ---: | ---: |
| Four-book lookup workload | 14.3301 | 28.6651 |
| Repeated lookup (hit only in enabled mode) | 12.9071 | 30.6395 |
| First lookup after explicit invalidation (miss) | 30.6988 | 34.9590 |
| Purchase | 64.2619 | 74.1587 |
| Begin invalidation, no database write | 12.3084 | 13.3793 |
| Complete invalidation, no database write | 15.3393 | 17.4779 |

Every row has 300 successful measured samples per mode. The cached workload's
observed hit ratio was 100%; disabled mode had 0%. This deliberately small working
set fits the 128-book cache after warmup. It is not representative of a catalog
larger than capacity or a workload with frequent mutations. LRU correctness and
eviction are covered by unit tests, not this cache-fit latency experiment.

The lookup mean decreased by 50.01%, using
`100 * (disabled_mean - enabled_mean) / disabled_mean`.
The purchase means differed by 13.35%, but purchases never use the Frontend cache:
this difference must not be attributed causally to caching. Host scheduling,
logging, SQLite, and network variability remain confounders. Standard deviations
and p95 values are in the summary CSV; no statistical significance is claimed.
Modes run sequentially, alternate their order across rounds, and start each round
with identical Catalog records. They retain equal-length Order histories across
rounds rather than clearing database tables. Setup is through HTTP, never SQL.

Enabled-mode begin plus complete averaged **27.6477 ms** as the sum of paired
request latencies. This measures two no-op protocol HTTP requests, excluding all
database write time, inter-request client work, and replica synchronization.
The first lookup afterwards averaged 30.6988 ms because invalidation forced a
Catalog read. Full automatic consistency overhead remains pending integration.

## Graphs

![Lookup workload comparison](lab2-results/host-baseline/lookup-comparison.png)

![Cache hit and forced miss comparison](lab2-results/host-baseline/hit-vs-miss.png)

![Purchase comparison, excluding automatic consistency](lab2-results/host-baseline/purchase-comparison.png)

![No-op consistency protocol overhead](lab2-results/host-baseline/consistency-overhead.png)

![First lookup after invalidation](lab2-results/host-baseline/post-invalidation.png)

## Observed integration defect

In all three cache-enabled rounds, Catalog ended with 20 copies while the warmed
Frontend cache still returned 130. Cache-disabled mode returned 20. Both modes
started each purchase workload with 130 copies at price 12.50 and performed
10 warmup plus 100 measured purchases, each buying exactly one copy. The existing
Catalog does not call begin/complete and does not synchronize replicas. This
stale-cache observation is expected evidence of the missing backend integration;
it is not a passing system-level consistency result. The script deliberately
records it in metadata instead of silently invalidating after every purchase.

Actual [CLI and protocol sample output](lab2-results/host-baseline/sample-program-output.txt)
was captured against these host services. The output phase explicitly evicted its
cache before CLI capture, then demonstrated a manual begin, blocked lookup, safe
rollback acknowledgement, and fresh lookup. This demonstrates the Frontend API
only; it is not evidence of automatic Catalog callbacks.

## Verification scope and blockers

The existing 52 tests remain part of the full suite. New tests cover experiment
validation, real host HTTP, and opt-in replicated integration. The five replicated
tests skip unless `BAZAR_LIVE_CONFIG` is set. If explicitly configured services
are unavailable or fail the protocol, tests fail rather than silently skipping.
See [execution instructions](lab2-execution.md) for the disposable fixture contract.

The final recorded run discovered **67 tests: 62 passed and 5 skipped**, with zero
failures or errors. This includes all 52 existing tests, six experiment-tool unit
tests, and four available real-HTTP host integration tests. The five skipped
tests are exclusively the pending replicated-deployment checks. Their skip
messages and Docker's actual unavailable-engine response are retained in the
transcript. Available host checks include simultaneous purchases from two workers
alongside uncached lookups; they verify exactly eight stock decrements.

| Required replicated experiment | Current status | What is needed |
| --- | --- | --- |
| Frontend reaches both Catalog replicas | Pending | Two real Catalog replicas and URL wiring |
| Frontend reaches both Order replicas | Pending | Two real Order replicas and receipt/log evidence |
| Real two-replica round robin | Pending | Replicated deployment; test code is prepared |
| Automatic invalidation after updates/purchases | Blocked | Catalog callback integration |
| Stock/price agreement between Catalog replicas | Blocked | Backend synchronization implementation |
| Concurrent replicated purchases/lookups | Pending | Automatic protocol and synchronized replicas |
| Docker/Gunicorn measurements | Blocked | Running Docker Linux engine and updated Compose |
| Database-write plus replication consistency overhead | Pending | Completed backend integration |

No Catalog, Order, Docker Compose, service database, or public REST contract was
modified. The final test transcript and actual Docker readiness output are saved
in `lab2-verification.txt`. Existing Lab 1 design and verification records retain
their historical results and are not overwritten.
