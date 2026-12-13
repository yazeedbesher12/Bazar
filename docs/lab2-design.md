# Bazar.com Lab 2 design and evaluation

Ahmad Khaled Mustafa Mayaleh - 12217338

Yazeed Khaled Ahmad Besher - 12218356

An-Najah National University | Distributed and Operating Systems | 13 December 2026

## Architecture and independent ownership

Normal operation has five threaded Flask services: one Frontend, two Catalogs
and two Orders. An optional sixth cache-disabled Frontend is benchmark-only.
Each backend owns one SQLite database in an exclusive volume; each Frontend owns
its own recovery ledger. No replica opens or attaches another replica's file.
Replication and callbacks use authenticated HTTP REST. Docker validation used
one host; deployment on separate machines was not verified.

The Frontend retains public search, info and purchase APIs and independent locked
round-robin selectors. A bounded 128-entry LRU stores validated successful info
response bytes. Hits avoid backend selection. Search, purchases and errors bypass
storage. All seven books are seeded by inserting missing IDs, preserving existing
values. The assignment does not specify new topics: books 5-6 use computer science
and book 7 regional interest. Original topics and books remain intact.

## Fixed-primary replication protocols

Each Catalog persists membership, versioned books and immutable operation
journals. The secondary forwards writes to the fixed primary. A single coordinator
serializes mutations, checks nonnegative stock and overflow, and computes the
stored before/after result. Canonical request fingerprints detect conflicting
operation-ID reuse. The durable progression is prepared, committed, applied,
verified and done. Both nodes prepare before the primary records its commit
decision. Each applies the stored result and version in a short local transaction.
No outbound HTTP call holds a SQLite write transaction. Replicas are verified
before successful completion; replay never reapplies the business delta.

Both Orders accept purchases but a fixed primary owns coordination. Each has an
independent attempt ledger and immutable, sequenced events with fingerprints,
per-attempt versions and previous-event hashes. Reserved/pending and dispatch
intent are replicated before one Catalog PATCH. Its operation ID is the attempt
ID. Completed or failed outcomes replicate before acknowledgement. Replayed keys
through either Order return the durable outcome after agreement. Pending and
unknown attempts never automatically dispatch again. Public inspection checks
both histories. The protocols retain the existing response contracts.

<!-- pagebreak -->

## Cache invalidation and restart admission

Every supported Catalog mutation, including price, restock, purchase decrement
and combined updates, first sends begin to every configured Frontend. Durable
acknowledgements precede book changes. Begin evicts the entry, advances its
lookup generation and blocks that operation. In-flight lookups are checked again
before response admission. CACHE_ENABLED=false retains the same guards. Logs
record actual hits, misses, selected replicas and callback IDs.

After both Catalog rows, versions and required durable journals agree, Catalog
sends synchronized completion. A verified business rejection can report
rolled_back. Uncertain outcomes retain blocks. Duplicate callbacks are idempotent;
conflicting reuse is rejected. Committed recovery rolls forward from the stored
result, never blindly restores an earlier snapshot or repeats the quantity delta.
A completion delivered to one Frontend can release that process after verified
replica agreement while the other remains safely blocked.

A restarted Frontend reloads its durable invalidation ledger, empties the LRU and
creates a fresh process incarnation. The REST deployment blocks info, search and
purchase until explicit authenticated registration. Health and internal callbacks
remain reachable. The Catalog primary reconciles both replica journals, restores
known blocks and issues a durable grant bound to Frontend URL, ledger identity,
incarnation and a fresh registration ticket. Delayed activation for an old
incarnation is rejected. Unknown or orphaned begins require explicit reconciliation;
timeouts never clear them. /ready, rather than /health, controls admission.

## Failure evidence and limitations

Phase 4 real Docker faults covered peer outages, partial Catalog application,
partial Order completion, lost begin/complete acknowledgements, unknown purchases
and restarts. Divergent replicas blocked public reads. Recovery synchronized the
stored result after repair. A lost purchase response produced one business PATCH;
explicit journal-based recovery did not decrement again. Eight purchases competing
for three copies produced three successes and five out-of-stock failures, with
zero remaining stock. Backend records survived restart unchanged.

There is no automatic primary failover, election or cross-service distributed
transaction. Writes depend on peer availability. Independent local SQLite commits
can occur at different times; uncertainty reduces availability rather than being
reported as synchronized. One worker with eight threads per service and bounded
outbound/admission slots leave callback capacity. Full-history comparisons and
unbounded journal retention suit a small lab, not production scale. Trusted internal
callers are assumed; separate-host deployment needs protected links and fencing.

## Future improvements

Proposed work includes actual multi-machine partition/host-loss validation,
incremental durable log synchronization with verified snapshots and retention,
operator-friendly orphan recovery, and consensus-based election with fencing.
These are not implemented features. Existing incarnation-bound durable admission
must remain mandatory while improving recovery availability.

<!-- pagebreak -->

## Final REST performance evaluation

The final run recorded 4,800 timed requests with zero HTTP or correctness failures.
Each of sixteen mode/phase groups has 300 samples: three alternating rounds,
100 repetitions and ten excluded warmups per phase. Both modes use the same
backend pair and four-book query sequence. Book 1 resets through HTTP to 130
copies at 12.50; 110 purchases per mode run leave 20. E/D below means caching
enabled/disabled. Summary CSV supplies medians, sample SDs and failure counts.

```
Phase                         Mean E/D ms        p95 E/D ms
Lookup workload                14.20/   27.76     32.59/   46.70
Repeated lookup                15.62/   28.17     33.21/   47.69
Forced miss                    25.53/   25.83     43.95/   45.09
After automatic update         24.71/   26.39     43.95/   43.21
Purchase                      684.20/  613.54    901.32/  816.31
Synchronized update           261.07/  255.35    336.87/  322.96
Protocol begin                 23.40/   24.03     43.16/   43.58
Protocol complete              22.77/   23.04     42.81/   43.15
```

Observed workload latency reduction was 48.87%.
Enabled workload and repeated lookups each yielded 300 hits; forced and actual
post-update lookups each yielded 300 misses. Disabled lookups logged no cache
events. These classifications were observed in real logs. Paired enabled begin
and complete request durations averaged 46.17 ms.
They include durable Frontend tracking but exclude Catalog book mutation.
Synchronized updates include REST phases, callbacks and transport; their total
does not isolate pure replication overhead. Purchases bypass caching, so mode
differences do not establish a causal cache effect.

The client measured real HTTP using perf_counter_ns. JSON decoding, log draining
and correctness probes were outside timing. Containers used Python 3.12.16,
SQLite 3.46.1, Flask 3.1.2 and Gunicorn 23.0.0 on Docker Desktop WSL2. There were
24 history/readiness checkpoints and 660 verified purchases including warmups.
Both Catalog journals and Order event histories agreed. The full suite passed
all 139 tests, including five real Docker integration tests, with no skips.

The historical shared-storage lookup means were 11.614/21.221 ms; those 4,800
samples remain separate and do not measure this REST implementation. Extra
network hops, durable tracking and history comparisons add work, but host state
and accumulated histories prevent causal attribution. Sequential local results
establish neither statistical significance, throughput nor multi-machine behavior.

Reproduce with compose.rest.yaml and the optional benchmark override, exclusive
volumes, tools.lab2.rest_start, authenticated registration and an actual live JSON
fixture. Run unittest discovery, tools.lab2.benchmark with 3 rounds/100 repetitions/
10 warmups, then tools.lab2.audit_results and tools.lab2.render_design. Commands,
raw/summary CSV, six plots, service logs and SQL evidence are under
docs/lab2-results/rest-replicated-run. The source tree was uncommitted at base
32814a8; measured file hashes are archived. Historical evidence remains preserved.
