# Lab 2 installation, integration, and experiments

## Current readiness

On 2026-12-11, local main matched the fetched GitHub main. Compose defined
`frontend`, `catalog`, and `order`, with one Catalog database and one Order
database in separate volumes. Catalog had no replica synchronization or calls
to the Frontend invalidation endpoints. Order called a single Catalog URL.
Docker CLI 29.6.1 and Compose v5.3.0 were available, but the Linux engine pipe
`dockerDesktopLinuxEngine` was absent. No containers were built or started.

Real two-Catalog/two-Order round robin, automatic invalidation around mutations,
replica agreement, concurrent replicated purchases, and Docker performance remain
**pending Ahmad's backend and Compose integration**. No backend/Compose/database
implementation was changed to make these tests appear to pass.

## Install host tooling

Use Python 3.12+ and a virtual environment. The host used for the checked-in
baseline ran Python 3.14.3 on Windows. Service dependencies remain unchanged.
That measured host environment had Flask 3.1.3, Werkzeug 3.1.8, requests 2.31.0,
and Matplotlib 3.11.0. These differ from some container requirement pins; the
baseline is not a measurement of the pinned Linux images. Both cache modes used
the same host dependencies.

```powershell
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -r frontend/requirements.txt -r catalog/requirements.txt -r order/requirements.txt -r client/requirements.txt -r tools/lab2/requirements.txt
./.venv/Scripts/python.exe -m unittest discover -s tests -v
```

The suite always runs the original unit tests and four real-HTTP host checks.
Those checks use six separately loaded Flask applications in a single Python
process, actual loopback HTTP, random available ports, temporary Catalog/Order
databases per mode, and threaded Werkzeug servers. They do not use mocked HTTP.
Temporary fixtures are closed and removed on exit; normal application databases
and Docker volumes are not accessed. Host execution is a measurement fixture,
not the required Linux/Gunicorn deployment.

## Run the available baseline

```powershell
./.venv/Scripts/python.exe -m tools.lab2.benchmark --host --output docs/lab2-results/new-host-run --rounds 3 --repetitions 100 --warmup 10
```

Choose a new output directory for every run; existing measurements are not
overwritten. The script writes raw `measurements.csv`, `summary.csv`,
`metadata.json`, five PNG graphs, a Markdown results table, and actual CLI/protocol
sample output. Matplotlib is a host-tooling dependency only.

To regenerate the three-page PDF from `docs/lab2-design.md`:

```powershell
./.venv/Scripts/python.exe -m pip install -r tools/lab2/report-requirements.txt
./.venv/Scripts/python.exe -m tools.lab2.render_design
```

The design PDF was rendered and visually inspected on all three pages. These
optional report dependencies do not affect the service containers.

Each round uses identical workloads in enabled/disabled mode and alternates mode
order between rounds. Four seeded books are read repeatedly. Each phase has
warmups that are omitted from timing samples. Before purchases, fixture setup
sets book 1 to price 12.50 and quantity `repetitions + warmup + 20`; exactly
`warmup + repetitions` copies are bought, leaving 20. Both modes' initial full
book records are compared. Public Catalog PATCH performs setup; no direct DB
edits are used. All backend calls are made once, with redirects disabled.

The repeated-book phase measures observed cache hits; explicit begin/complete
requests force misses in the post-invalidation phase. Begin/complete operate on
already consistent data without a database mutation: this isolates protocol
HTTP overhead, not actual database/replication time. Cache events are read from
exclusive Frontend log intervals, not inferred solely from the scheduled workload.
Cache-disabled mode must report no hit/miss events. Failed samples are retained
with their status (0 for network failure), excluded from successful averages,
and cause the run to fail with an error recorded in metadata.

Purchases are timed through the existing Order implementation. In the current
host baseline they do **not** include Catalog callbacks or replica synchronization.
The script records the final Frontend/Catalog comparison; stale cached stock in
enabled mode is a documented integration failure, not repaired silently. Explicit
manual invalidation is used for fixture setup and the isolated protocol phase.
The sample-output phase invalidates its own cache before capturing CLI output.

See [measured results](lab2-results/host-baseline/results.md) and
[experiment discussion](lab2-results.md) for interpretation. Latencies include
host HTTP and service processing, exclude client-side JSON decoding and log
analysis, and are specific to this machine. No throughput or statistical
significance claim is made from this small local benchmark.

## Enable replicated integration tests

Ahmad must first supply a **disposable deployment with exclusive access**:

1. Two Catalog replicas with separate database ownership and actual stock/price
   synchronization, two Order replicas, and a Frontend configured with both URL
   lists. Keep the existing single Gunicorn worker per Frontend until shared
   consistency coordination exists.
2. Automatic calls following [the invalidation contract](cache-invalidation-api.md)
   around every Catalog mutation, including stock decrements issued by Order.
   Completion must wait for agreement on every routable Catalog replica.
3. A second Frontend with `CACHE_ENABLED=false` for benchmarking. It must receive
   the consistency callbacks too. This is experiment infrastructure for the
   Compose owner; this change does not add it to Compose.
4. Logs readable by the test runner: each Frontend's INFO log and both Order
   logs. Capture them before the run and do not rotate/truncate them during it.
   The runner must have exclusive traffic access for log counts to be meaningful.
5. The standard four seeded book IDs and writable public Catalog update API.

Copy [the configuration example](lab2-live-config.example.json) outside tracked
configuration, set the actual published URLs and log paths, and set
`catalog_targets`/`order_targets` to the exact internal URLs logged by Frontend.
The example is a proposed fixture contract, **not an existing Compose topology**.
Both Frontends may share the same replicated backend fixture because cache modes
run sequentially with the same explicit resets. Callbacks must fan out to both.

```powershell
$env:BAZAR_LIVE_CONFIG = 'D:/bazar-fixtures/live-config.json'
./.venv/Scripts/python.exe -m unittest tests.test_lab2_live -v
./.venv/Scripts/python.exe -m tools.lab2.benchmark --config $env:BAZAR_LIVE_CONFIG --output docs/lab2-results/replicated-run --rounds 3 --repetitions 100 --warmup 10
```

The five opt-in tests verify real Catalog alternation using uncached searches;
real Order alternation using purchase receipts and the matching replica logs;
automatic paired begin/complete operation IDs; equal Catalog values after price,
stock, and purchase mutations; final fresh Frontend values; and overlapping
purchases/lookups (successful reads or temporary consistency errors).
An unavailable explicitly configured service is a test failure, not a skip.
Without `BAZAR_LIVE_CONFIG`, the five tests skip with an explicit pending reason.

Mutation tests reset book 1 to 64 copies at price 12.50. They intentionally change
only the disposable fixture and do not restore production data. Do not point this
configuration at a shared team stack or a normal database. Protocol-only tests do
not establish backend integration: the automatic-callback tests must also pass.

Once the Compose owner supplies the replicated topology and Docker is running,
build and start that approved disposable project using its provided configuration.
Verify all health checks, publish the log captures, then run the commands above.
Do not reuse the current single-replica Compose file as evidence of replication.

## Remaining limitations

The cache and consistency tracker are process-local and reset on restart. A
recovery coordinator must replay unresolved operations before lookup traffic
resumes. Completed IDs are retained without a bound, and trusted internal callers
are assumed. The Frontend cannot verify the truth of a synchronization claim.
Future work includes durable/shared coordination, safe deduplication retention,
restart readiness, fault-injection runs, independent replica failure experiments,
and container/Gunicorn benchmarks after real backend integration.
