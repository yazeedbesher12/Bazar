# Independent REST Docker verification

This run uses independent REST replication and durable Frontend admission from
Phases 1-3. The earlier shared-storage Docker archive and benchmark directories
retain their original evidence. This phase collected functional verification.
It did not measure new performance results or regenerate the design PDF.

## Topology and isolation

The normal configuration is compose.rest.yaml with exactly five services.
compose.rest.benchmark.yaml adds a sixth cache-disabled Frontend for experiments.
The verification project was bazar-rest-phase4-i0ql7vkp. Docker assigned available
loopback host ports, which were rediscovered after each restart.

| Service | Exclusive project volume | Database path |
| --- | --- | --- |
| catalog-primary | rest_catalog_primary_data | /data/catalog.sqlite3 |
| catalog-secondary | rest_catalog_secondary_data | /data/catalog.sqlite3 |
| order-primary | rest_order_primary_data | /data/order.sqlite3 |
| order-secondary | rest_order_secondary_data | /data/order.sqlite3 |
| frontend | rest_frontend_data | /data/invalidations.sqlite3 |
| frontend-disabled, experiment only | rest_frontend_disabled_data | /data/invalidations.sqlite3 |

All volume names above carry the Compose project prefix. Container inspection
confirmed six distinct named volumes, one mount per service, and correct roles,
peer IDs, URLs, epochs, callbacks and database paths. Each backend can open only
its mounted database. Both Catalogs serve matching books while retaining distinct
membership records. Both Orders have matching attempt/event histories in separate
databases. All six DNS names resolved and returned health 200 from each container.

Docker client/server were 29.4.0 with Compose v5.1.2 on Docker Desktop's Linux
WSL2 engine. The engine was initially unavailable at dockerDesktopLinuxEngine.
docker desktop start restored it before any build or container verification.
Containers used Python 3.12.16, SQLite 3.46.1, Flask 3.1.2, requests 2.32.5 and
Gunicorn 23.0.0. Each service used one worker and eight threads. Frontend allowed
three outbound forwards. Order allowed one active coordinator and one queued
caller, with additional callers receiving 503.

## Configuration and commands

Three independent 64-character random tokens and the deployment epoch were
written to a private temporary .env.rest.local. No real token is in this report
or the evidence archive. .env.example contains blank credential fields.
The project used port variables set to zero to obtain available host ports.

The commands executed from the repository root included the following.

```powershell
docker info
docker desktop status
docker desktop start
docker compose version
$project = 'bazar-rest-phase4-i0ql7vkp'
$dir = Join-Path $env:TEMP $project
python -m tools.lab2.rest_start --project $project --env-file "$dir/.env.rest.local" --benchmark --build
```

The startup tool validates the resolved topology and credentials, builds images,
starts the four backends before the Frontends, checks health, checks both Order
identities and ledger agreement, and performs explicit authenticated Frontend
registration. /ready must return 200 before normal traffic is admitted.

The final REST configuration enables FRONTEND_RECOVERY_PROTECT_ALL=true. Both
Frontends were recreated with that setting and verified to return 503 for info,
search and purchase while /health remained 200. SQL snapshots confirmed those
blocked purchase probes created no attempt or decrement. Authenticated
registration then admitted both Frontends. Legacy mode and the Phase 3 default
info-only gate retain their previous behavior.

The verification drivers used docker inspect, docker port, docker exec and
docker logs -f. BAZAR_LIVE_CONFIG pointed to generated actual URLs and readable
logs. Its frontend_token_env field named BAZAR_FRONTEND_RECOVERY_TOKEN, populated
only in the test process environment. The existing live test assertions were
preserved. Administrative callbacks read the credential through Probe.

```powershell
python -m unittest tests.test_lab2_live -v
python -m unittest discover -s tests -v
python -m compileall -q frontend catalog order tools tests
git diff --check
```

## Live synchronization and concurrency

The initial five opt-in live Docker tests all passed in 10.596 seconds. They
verified real Catalog alternation, real Order alternation with matching ingress
logs, automatic invalidation, equal stock/price and eight purchases alongside
32 lookups. The complete final suite result is recorded below after verification.

Both Catalogs returned all seven titles. A purchase through Frontend replayed
through the other Order returned the identical completed receipt, decremented
book 2 from ten to nine, and created exactly one Catalog operation.

Eight purchases through the actual Frontend with two concurrent buyers competed
for three copies of book 3. Three returned 201 and five returned 409. Both
Catalogs ended at zero. Both Order databases recorded three completed and five
failed attempts with matching IDs. No negative stock or duplicate decrement
was observed.

## Fault injection and recovery

All faults affected only this disposable project. The drivers retained actual
request results, local SQL records and service logs.

| Fault | Actual observation |
| --- | --- |
| Catalog primary unavailable | Secondary writes and reads returned 503, Order could not dispatch, stock remained unchanged. |
| Catalog secondary unavailable | Primary refused the mutation, affected uncached reads failed safely, stock remained unchanged. |
| Order primary unavailable | Secondary refused coordinated purchase processing and no decrement occurred. |
| Order secondary unavailable | Primary refused purchase admission and no decrement occurred. |
| Secondary Catalog apply failure | A temporary trigger left primary at nine copies/3.50/version one and secondary at ten/10.00/version zero. Both Frontends blocked. |
| Frontend restarted during that partial write | New incarnation stayed non-ready and registration failed while the trigger remained. After repair, registration completed the stored commit and verified equal rows before admission. Delayed old-incarnation activation returned 409. |
| Secondary Order completion failure | Primary had provisional completed state while secondary retained pending. Public inspection failed closed on both. Explicit recovery synchronized the one completed receipt after repair. |
| Lost begin acknowledgements | A proxy forwarded both begins to the real Frontend, then discarded responses. No Catalog journal or stock write occurred. The pending ID survived Frontend restart and blocked admission until explicit orphan reconciliation. |
| Duplicate callback | Replaying the reconciled begin returned rolled_back without reopening the block. |
| Lost completion acknowledgements | Both Catalog files held nine copies at 12.75/version one. One Frontend had accepted completion and the other remained blocked. Stored-operation recovery completed callbacks with one journal and one decrement. |
| Lost Catalog purchase response | Order recorded unknown on both replicas after Catalog committed. Recovery inspected the Catalog journal and synchronized the completed receipt. Proxy logs contained exactly one business PATCH. |
| Backend restart | Every column of all four backend database snapshots matched before and after restart. |
| Frontend restart after reconciliation | Info remained blocked until authenticated registration. Both persistent ledgers retained their identities and operation history. |
| Internal authentication | All four backend internal endpoints and Frontend recovery state rejected requests without their required token. |

The callback proxy logs preserve upstream 200s despite deliberately discarded
acknowledgements. Temporary triggers and injected hostname aliases were removed
inside the disposable containers before the final healthy run.

One harness defect interrupted the first fault attempt. It tried to rediscover
all published ports while a service was intentionally stopped. The corrected
driver retained existing addresses while stopped and rediscovered them after
start/restart. It resumed after starting the stopped primary. Both interrupted
transcripts remain in the archive. This error did not reset any data.

## Evidence and limits

[The evidence archive](lab2-rest-docker-evidence.zip) contains redacted resolved
configuration, actual drivers, test transcripts, all six service logs, callback
proxy traces, SQL snapshots and cleanup output. Private environment files and
SQLite database files are excluded. Archive content is checked against the three
actual token values before publication.

The implementation still uses fixed primaries, requires peers for writes and
can return 503 under contention. It has no automatic election or cross-service
distributed transaction. All containers ran on one Docker host. Separate-machine
network partitions and host-loss behavior remain unverified. Performance must be
remeasured with this REST topology in Phase 5. Earlier shared-storage timings
cannot establish its performance.

## Final verification and cleanup

The final full unittest run executed **132 tests in 770.576 seconds: 132 passed,
zero failed, zero skipped**. All five external live tests executed against this
Docker deployment. Python compilation and `git diff --check` also passed.

Final SQL inspection found 50 matching Catalog journals, all `done`, equal
seven-book rows, and matching Order attempt/event histories: 30 completed,
five failed, no pending or unknown attempts. Final quantities for books 1-7
were 60, 8, 0, 9, 9, 10 and 9. These are functional fixture results, not
performance measurements. Repeating the final startup preflight succeeded.

Cleanup ran Compose `down --volumes --rmi local` with the explicit disposable
project and both REST files. Before removal, every target volume was checked
against the expected project name and Compose ownership label. Afterwards,
project-filtered inventories confirmed zero containers, volumes, networks and
project image tags. The six unrelated stopped containers remained present.
The finalizer was first invoked with the system Python, which lacked requests;
it was rerun using the project virtual environment. PowerShell classified Docker's
stderr progress as NativeCommandError in that transcript. The finalizer nevertheless
reached its successful cleanup assertions, and a separate inventory check confirmed
the project resources were absent. These harness issues were not test failures.
Sanitized verification files and the private environment file remain outside
the repository in the temporary project directory; neither credentials nor
SQLite files are in the archive.

The normal five-service configuration and optional six-service configuration
both passed resolved validation. The actual run used the optional sixth service.
The historical 4,800 samples and final PDF were preserved. The independent REST
stack is ready for Phase 5 performance measurement with a fresh disposable
fixture; no Phase 5 measurements were performed here.
