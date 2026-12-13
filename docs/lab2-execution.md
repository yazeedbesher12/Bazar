# Lab 2 execution and evaluation

## Current independent REST deployment

The normal application uses compose.rest.yaml: one Frontend, two Catalogs and
two Orders. Each backend owns its own SQLite volume. Frontend has an exclusive
durable invalidation ledger. compose.rest.benchmark.yaml adds a cache-disabled
Frontend with a sixth exclusive volume for experiments only. No replica opens
another replica's database file. All synchronization uses authenticated HTTP.

Install Python 3.12+ and Docker Engine with Compose. In a virtual environment,
install catalog/requirements.txt, frontend/requirements.txt, order/requirements.txt,
client/requirements.txt and tools/lab2/requirements.txt. PDF generation additionally
uses tools/lab2/report-requirements.txt. Existing services run in Linux containers.

Copy .env.example to ignored .env.rest.local. Supply three distinct private random
tokens of at least 32 characters and a deployment-specific REPLICATION_EPOCH.
Select unused ports, or set the six *_PORT entries to 0 for Docker-assigned ports.
Do not reuse normal application volumes for experiments.

```powershell
python -m tools.lab2.rest_start --project bazar-my-rest-run --env-file .env.rest.local --build
# Experiments only: add --benchmark to the startup command.
```

The tool validates resolved service membership and exclusive mounts, builds images,
starts backends before Frontends, uses bounded health polling, verifies Order
identities and matching ledgers, then explicitly registers every Frontend using
its private credential. Catalog registration verifies book/version and durable
journal agreement. Public info, search and purchase stay blocked before admission
in this configuration. /health alone is liveness; require /ready HTTP 200.
Never bypass the gate or clear an unresolved invalidation to admit traffic.

The command prints actual loopback URLs. Rediscover ports after recreate/restart.
Each service uses one Gunicorn worker with eight threads. Frontend permits three
outbound requests; Order serializes mutations with one additional queued caller.
These limits leave capacity for replication and invalidation callbacks.

## Live tests and controlled benchmarks

Use [the example fixture](lab2-live-config.example.json) and populate actual URLs
and readable streamed Frontend/Order logs. The JSON contains environment-variable
names, never credentials. Set BAZAR_FRONTEND_RECOVERY_TOKEN,
BAZAR_CATALOG_REPLICATION_TOKEN and BAZAR_ORDER_REPLICATION_TOKEN in the client
process from the private deployment environment. Both modes must use the same
backend pair and list the other Frontend under verification_frontends.
Use docker logs -f for each service before testing and timing.

```powershell
$env:BAZAR_LIVE_CONFIG = 'C:/temporary-disposable-fixture/live.json'
python -m unittest discover -s tests -v
python -m tools.lab2.benchmark --config $env:BAZAR_LIVE_CONFIG --output docs/lab2-results/my-new-run --rounds 3 --repetitions 100 --warmup 10
python -m tools.lab2.audit_results docs/lab2-results/my-new-run
python -m tools.lab2.render_design
python -m compileall -q frontend catalog order tools tests
git diff --check
```

Choose a new output directory; existing raw measurements are never replaced.
The archived Phase 5 driver shows exact port discovery, authenticated startup,
log capture, configuration creation, SQL inspection, test execution and scoped
cleanup. See [final results](lab2-results.md) and the
[Phase 4 Docker verification](lab2-rest-docker-verification.md).

Each of three rounds alternates mode order. Every mode resets book 1 through
HTTP to 130 copies at 12.50. Each phase excludes ten warmups and measures 100
requests. Identical four-book lookup sequences fit the 128-entry LRU. There are
eight recorded phases per mode, including separate begin and complete requests:
4,800 samples overall, 300 per mode/phase. 660 purchases include 600 timed and
60 warmups. Setup requests, health checks, replica inspection and log draining
are outside latency timers. No other workload uses the disposable deployment.

Protocol-only begin/complete operates on unchanged, already consistent data.
In REST mode these timings include durable Frontend ledger writes. Their paired
sum is the sum of two request durations, not a pure network or replication cost.
Forced misses follow these explicit no-op invalidations. Automatic post-update
lookups follow real price updates alternating between Catalog endpoints.
Synchronized-update timing includes forwarding, durable REST phases, local SQLite
transactions, callback fanout and response transport; it does not isolate pure
replication cost. Purchase differences cannot be causally attributed to caching.

With rest_replication=true the benchmark checks full Catalog book/version/journal
agreement, Order attempt/event agreement, terminal states and Frontend readiness
between phases. Each purchase is checked for one versioned Catalog decrement,
expected stock and a matching persisted receipt on both Orders. Both Frontends
are checked for freshness after price updates. A correctness failure stops the
run and preserves partial CSV and failed metadata. HTTP failures remain counted;
summary latency describes successful requests, with failure totals shown separately.
Observed cache events come from service logs, not assumed request classifications.
Latency uses perf_counter_ns around the actual HTTP request and response body;
JSON decoding, consistency probes and bounded log draining occur afterwards.
Summary SD uses the sample estimator and p95 uses nearest rank.

## Recovery and cleanup

Fixed primaries never auto-promote peers. An unavailable peer or unresolved
journal blocks safe operations. Repair the dependency, inspect operation IDs and
use explicit recovery as described in [Catalog replication](catalog-rest-replication.md),
[Order replication](order-rest-replication.md) and [Frontend recovery](frontend-recovery.md).
Never automatically repeat an ambiguous business mutation. Restarted Frontends
reload persistent invalidations and remain blocked until authenticated admission.
There is no cross-service distributed transaction.

Capture evidence first. Remove only the disposable Compose project using its
exact project name, environment file and Compose inputs with down --volumes
--rmi local. Verify ownership labels and follow-up inventories. Never use global
prune or remove normal application databases. The final run used one Docker host;
separate-machine execution remains unverified. Each SQLite file needs local
filesystem locking on its owning host; no shared filesystem is required by REST.

## Historical evidence

compose.yaml with compose.lab2.yaml retains the earlier shared-storage deployment.
[The old backend runbook](lab2-backend.md) applies only to that mode. The
[4,800-sample shared-storage run](lab2-results/replicated-run/results.md),
[failed historical log-capture attempt](lab2-results/replicated-attempt-log-delay/metadata.json)
and [single-replica host baseline](lab2-results/host-baseline/results.md) retain
their original files and scope. They are not measurements of independent REST
replication. Lab 1 instructions and evidence remain historical records.
