# Final Lab 2 submission audit

Audit date: 13 December 2026. Phase 5 independent REST benchmarks and same-host
Docker verification are complete. Recommendation: **NOT READY for an unqualified
final submission under the strict separate-machine requirement**. The application
now has independent backend databases and REST synchronization, removing the old
shared-file architectural dependency. Actual operation on separate machines is
still unverified. Obtain the official handout and perform that validation or obtain
explicit instructor acceptance before claiming full compliance. No commit or push
was authorized or performed.

The official assignment handout is absent from the repository. This audit uses
the user's documented requirements and checklist and does not certify unseen rubric
details. The distinction below is deliberate: separate processes, separate storage,
network replication and actual separate-host execution are different claims.

| Requirement | Classification | Evidence and qualification |
| --- | --- | --- |
| Seven books | Fully satisfied | All IDs 1-7, original data preserved; new topic assumptions documented. |
| Frontend cache | Fully satisfied | Bounded LRU, validated info bytes and observed hit/miss logs. |
| Cache consistency before writes | Fully satisfied in configured topology | Durable acknowledged begin on both serving Frontends before book mutations; generation checks reject overtaken lookups. |
| Two Catalog serving processes | Fully satisfied | Real Docker replicas, both selected by Frontend. |
| Independent Catalog storage | Fully satisfied | Exclusive local SQLite volumes; neither opens the other's file. |
| Two Order serving processes | Fully satisfied | Real Docker ingress on both replicas. |
| Independent Order storage | Fully satisfied | Separate attempt/event databases and REST synchronization; no shared ledger. |
| Backends on separate machines | Not verified; overall placement requirement partially satisfied | Implementation supports independent storage/HTTP peers, but all actual deployment tests used one Docker host. |
| Round-robin balancing | Fully satisfied | Independent selectors and real Catalog/Order route logs in five live tests. |
| Replica synchronization | Fully satisfied for fixed configured membership | Durable REST phases, versioned application, Order event replication and matching SQL records; peer-dependent availability. |
| HTTP REST communication | Fully satisfied | Business calls, backend synchronization and invalidation all use HTTP. Local SQLite transactions remain local. |
| Frontend restart consistency | Fully satisfied in tested topology | Durable invalidations, fresh incarnations/tickets and explicit authenticated admission; unresolved operations remain blocked. |
| Response-time experiments | Fully satisfied | 4,800 final REST timed requests, three alternating rounds, raw CSV and failure totals. |
| Cache enabled versus disabled | Fully satisfied | Equivalent workloads on one backend pair, optional sixth Frontend solely for experiments. |
| Invalidation overhead | Fully satisfied for documented metric | Separate begin/complete durations include durable Frontend tracking; total update does not isolate pure replication overhead. |
| Cache-miss latency | Fully satisfied | Forced misses and first reads after actual automatic updates, observed in logs. |
| Tables and plots | Fully satisfied | Six reproducible PNGs, pooled and per-round tables, medians, sample SD and nearest-rank p95. |
| Actual execution output | Fully satisfied | Client output, service logs, configurations, SQL snapshots and test transcripts. |
| Design report, English, 2-3 A4 pages | Fully satisfied | Three rendered and visually inspected A4 pages, both names/IDs, current architecture/results, limitations and proposed future work. |
| Instructions to run | Fully satisfied for tested Docker topology | Current REST Compose files, authenticated startup tool, live fixture example and reproduction guide. |
| GitHub submission structure | Partially satisfied | Complete source/tests/docs/evidence inventory exists. Work remains unstaged/uncommitted by instruction; publication and unseen packaging rules are not verified. |
| Unseen official handout details | Not verified | No official handout file was available locally. |

No known checklist item is wholly unimplemented. The important outstanding item is
physical multi-machine validation. No automatic failover or distributed atomicity
claim is made. There is no cross-service transaction. Writes need peers, uncertain
outcomes remain blocked/unknown, histories are unbounded and full-history checks
limit scalability. Internal HTTP assumes a trusted lab network; use protected
transport across untrusted links.

## Evidence and numerical checks

The final REST run has exactly 4,800 samples in sixteen groups of 300, with
iterations 0-99 in all three rounds. Independent recalculation matched stored
means, medians, sample standard deviations, nearest-rank p95, hit ratios and failure
counts. All six graphs reproduced byte for byte. Enabled lookup and repeated
phases each had 300 hits; forced and automatic post-update phases each had 300
misses. Disabled lookup phases had no cache events. There were zero HTTP failures.

Twenty-four untimed checkpoints compared Catalog books/versions and full journals,
Order attempts/events and Frontend readiness. All 660 purchases including warmups
mapped to unique successful Catalog decrements with one version increment. Matching
post-benchmark SQL records held 1332 done Catalog operations,
660 completed Order attempts and 1,980 Order events. After the live tests, matching
records held 1350 Catalog operations and Order states
{'completed': 672}. No pending or unknown attempts remained and stock was
nonnegative. Both Frontends were ready with no unresolved invalidations.

The full suite passed 139 tests in 576.179 seconds, zero failed and zero
skipped. All five real live Docker tests executed. Sixteen focused benchmark
regressions also passed. Python compilation and git diff --check passed.
The PDF has exactly three A4 pages and contains both existing student names/IDs.

The earlier 4,800 shared-storage samples, failed historical capture attempt,
single-replica host results, Lab 1 evidence and both earlier Docker archives are
unchanged. The previous uncommitted design report and audit were copied before
replacement and retained in the new evidence archive. The final PDF describes
the REST architecture; old shared-storage results are explicitly historical.

## Submission safety and cleanup

[Final results](lab2-results.md), [the measured dataset](lab2-results/rest-replicated-run/results.md),
[actual commands](lab2-results/rest-replicated-run/commands-and-environment.md),
[data audit](lab2-results/rest-replicated-run/data-audit.json),
[PDF audit](lab2-results/rest-replicated-run/pdf-audit.json), and
[sanitized archive](lab2-results/rest-replicated-run/evidence.zip) provide the
review trail. [The complete inventory](lab2-submission-files.txt) lists intended
files, excluding ignored environments, caches, secret configuration and databases.
SQL snapshots are JSON records rather than database files.

Only the fresh disposable Compose project was removed after ownership-label
verification. Follow-up inventories found zero project containers, volumes,
networks or image tags. The six unrelated stopped containers remained intact.
Private configuration and local source evidence remain outside Git in the
temporary project directory. No normal application database was reset or removed.

All pre-existing files remain present. Main still points to 32814a8, the index
is empty, and all changes remain local. No commit, push, reset, clean or stash was
performed. The remaining submission blocker is documented compliance/verification,
not a failed automated check.
