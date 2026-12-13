# Submission documentation

## Current Lab 2: independent REST replication

- [Three-page academic PDF](lab2-design.pdf) and [editable source](lab2-design.md).
- [Setup, authenticated startup, live tests and reproduction](lab2-execution.md).
- [Final REST results and analysis](lab2-results.md).
- [Raw samples, summary and graphs](lab2-results/rest-replicated-run/results.md).
- [Catalog protocol](catalog-rest-replication.md), [Order protocol](order-rest-replication.md)
  and [Frontend restart recovery](frontend-recovery.md).
- [Invalidation JSON contract](cache-invalidation-api.md).
- [Phase 4 actual Docker and fault verification](lab2-rest-docker-verification.md).
- [Submission compliance audit](lab2-submission-audit.md) and
  [complete intended file inventory](lab2-submission-files.txt).

The normal REST deployment has five services with independent backend databases.
A sixth Frontend is used only for cache-disabled experiments. Docker verification
used one host; actual separate-machine deployment is not verified. The audit
states that remaining compliance limitation explicitly.

## Historical evidence

- [Earlier shared-storage benchmark](lab2-results/replicated-run/results.md) and
  [Docker verification](lab2-docker-verification.md).
- [Single-replica Lab 2 host baseline](lab2-results/host-baseline/results.md).
- Lab 1 [design](design-report.md), [PDF](design-report.pdf),
  [verification](verification.md) and [actual output](sample-output.txt).

These retain their original architectures, limitations and measurements. They
must not be presented as measurements of the final independent REST stack.
The [root README](../README.md) points to the current deployment and preserves
historical Lab 1 workflows below it.
