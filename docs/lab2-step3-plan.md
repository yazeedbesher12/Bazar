# Lab 2 Step 3 implementation plan

Goal: provide repeatable integration verification, honest measurements, and final
documentation without changing Catalog, Order, or Compose.

Inspection on 2026-12-11: remote main matches local main; Step 2 is committed.
Compose has one Catalog and one Order. Catalog has neither replication nor
Frontend callbacks. Docker CLI is installed but its Linux engine is unavailable.

Approach: use real HTTP against isolated instances of the existing services for
a single-replica host baseline, and opt-in external integration tests for a future
replicated deployment. Do not simulate replication or present host timings as
Docker/replicated results. Existing service code stays unchanged.

- [x] Add and run failing unit tests for measurement summaries, input validation,
  log evidence, and live-test gating.
- [x] Implement shared real-HTTP experiment utilities and a disposable host
  fixture using temporary databases and threaded Werkzeug servers.
- [x] Implement opt-in replicated integration tests for real round robin,
  automatic invalidation, replica agreement, and concurrent purchase/lookups.
- [x] Implement controlled benchmarks, raw CSV export, summary tables, PNG plots,
  warmup, cache-event evidence, and explicit scope/failure metadata.
- [x] Run original and new tests, the available real-HTTP checks, and host
  benchmarks. Record actual program output and unresolved Docker/backend blockers.
- [x] Write a three-page design report, installation/rerun instructions, and
  results explanations. Review outputs and final changes, commit, and push main
  without force-pushing.

Review focus: avoid mutating non-disposable environments; never retry purchases;
do not report scheduled misses as measured cache hits; reject divergent replica
fixtures; retain failed/partial measurements without including them as successes.
