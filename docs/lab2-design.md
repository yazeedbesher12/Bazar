# Bazar.com Lab 2 design

## Page 1 - Architecture and responsibilities

Bazar.com is a Python/Flask distributed bookstore with independent Frontend,
Catalog, and Order HTTP services. Frontend exposes search, book information, and
purchase routes. Catalog owns the book database and atomic stock/price updates.
Order owns durable purchase-attempt records and calls Catalog to check a book
and decrement stock. The two services never share a database.

The intended Lab 2 deployment has one threaded Frontend, two Catalog replicas,
and two Order replicas. Frontend selects one backend per forwarded request using
independent round-robin sequences. Catalog replicas push invalidation to Frontend
before mutations and confirm completion only after every routable replica is safe
to read. Backend replication and the replicated Compose topology belong to Ahmad.

```
Client -> Frontend -> Catalog 1 / Catalog 2 -> book databases
                  -> Order 1 / Order 2     -> order databases
                         |
                         +-> Catalog update
Catalog coordinator -> Frontend begin / complete
```

This diagram describes the target integration. At verification time, the actual
Compose file still contained one Catalog and one Order; Catalog had no replication
or invalidation callbacks. The Frontend implements both URL lists and the complete
consistency API, but it cannot manufacture backend synchronization. Current
single-replica host measurements must be distinguished from the intended system.

Existing public routes are unchanged: GET /health, GET /search/{topic}, GET
/info/{book_id}, and POST /purchase/{book_id}. Search/info go to Catalog;
purchases go to Order. Frontend validates backend JSON, preserves successful raw
JSON bytes and decimal precision, sanitizes errors, and retains timeouts. It
never automatically retries or follows redirects for purchases, because a lost
response can hide a completed non-idempotent decrement.

Catalog and Order run in separate Linux containers in the intended deployment,
with their own persistent SQLite storage. Frontend needs no database. The existing
Gunicorn configuration uses one worker with four threads, binds to 0.0.0.0, and
logs to stdout. The host fixture used for available experiments is explicitly
different: independently loaded Flask instances, loopback HTTP, temporary separate
databases, and threaded Werkzeug in one Windows Python process.

<!-- pagebreak -->

## Page 2 - Load balancing, caching, and consistency

CATALOG_URLS and ORDER_URLS accept comma-separated replica URLs. Blank lists fall
back to the original CATALOG_URL and ORDER_URL. Each selector has its own lock
and index. Search and info misses share the Catalog sequence; purchases use the
Order sequence. Cache hits and blocked lookups consume no backend turn. There
is no automatic failover that could replay a purchase.

The bounded in-memory LRU cache uses an OrderedDict keyed by book ID and stores
only validated successful info-response bytes, including price and stock.
Successful gets promote recency, and puts evict the least recently used entry
when capacity is exceeded. CACHE_CAPACITY defaults to 128; CACHE_ENABLED defaults
to true and permits fair disabled-mode experiments. Search, purchases, updates,
and failed responses are never cached. Logs identify hits, misses, evictions,
selected replicas, operation IDs, and consistency state transitions.

POST /cache/updates/{book_id}/begin takes a unique 32-character lowercase hex
operation_id. Under the cache lock it evicts the book, increments its generation,
and registers the pending operation before acknowledging. Info lookups for the
affected book then return 503 consistency_unavailable with Retry-After: 1.
No cache lock is held during backend HTTP or JSON validation.

Catalog performs the database update and synchronizes all relevant replicas.
POST /cache/updates/{book_id}/complete accepts the same ID and one of three
outcomes: synchronized, rolled_back, or failed. Synchronized and safely rolled
back operations release their own block; failed or missing completions keep it.
All pending operations for a book must resolve before lookups resume. Multiple
concurrent logical mutations have different IDs and separate blocks.

A miss captures the book generation before HTTP and checks it again before
returning a backend response or inserting it into the cache. Invalidation during
HTTP makes even a delayed response arriving after completion obsolete. Error
responses receive the same check. These guards remain active with caching
disabled. Hits and final response admission are ordered against invalidation
under one lock; bytes admitted before begin may reach a client later because
network delivery cannot be recalled.

Duplicate begin/complete requests do not add or release extra blocks. Completed
IDs are retained so late duplicates cannot reopen updates. Conflicting reuse
returns 409; unknown completion returns 404. Frontend trusts Catalog's completion
claim rather than inspecting databases. The full request/response and recovery
contract is in docs/cache-invalidation-api.md.

<!-- pagebreak -->

## Page 3 - Evaluation, tradeoffs, and execution

Three alternating host benchmark rounds used identical four-book lookup
sequences, 100 measured repetitions per phase/mode/round, and 10 excluded warmups.
Each round reset book 1 through Catalog HTTP to 130 copies at price 12.50 before
110 purchases, leaving 20. Both modes' initial full book records were compared.
The run recorded 3,600 real HTTP measurements with no request failures. Raw CSV,
summary statistics, settings, snapshots, sample output, and five PNG charts are
stored under docs/lab2-results/host-baseline.
The host used Flask 3.1.3 and requests 2.31.0, rather than the container pins.

Mean lookup workload latency was 14.3301 ms with caching and 28.6651 ms without
(50.01% lower). Observed enabled-mode hit ratio was 100% after warmup because the
four-book working set fits the cache. Repeated hits averaged 12.9071 ms; forced
misses and first lookups after invalidation averaged 30.6988 ms. Begin and complete
no-op protocol requests averaged 12.3084 and 15.3393 ms, respectively. Their paired
sum excludes database writes and replication, so it is not full consistency cost.

Purchase means were 64.2619 ms enabled and 74.1587 ms disabled. Purchases bypass
the cache, so the 13.35% difference is observational and cannot establish a cache
benefit; host scheduling, logging, SQLite, and network noise remain confounders.
More importantly, current Catalog callbacks are absent: enabled-mode Frontend
still reported 130 copies after Catalog reached 20. This is a recorded integration
blocker. Replicated consistency, replica round robin, and Docker/Gunicorn results
remain pending, not inferred from unit tests or host measurements.

Install dependencies in a virtual environment using the service requirements and
tools/lab2/requirements.txt. Run python -m unittest discover -s tests -v. Run the
available experiment with python -m tools.lab2.benchmark --host --output
docs/lab2-results/new-run. For real replicas, configure the disposable JSON fixture
and BAZAR_LIVE_CONFIG, then run tests.test_lab2_live and benchmark --config. Detailed
commands and prerequisite log/configuration requirements are in docs/lab2-execution.md.
The benchmark rejects non-disposable fixtures and never retries purchases.

Local locks make this design simple and avoid distributed lock dependencies,
but state is process-local. Restart loses generations and pending operations;
recovery must reconcile backends before serving reads. Multiple Frontend workers
need shared coordination or acknowledged invalidation fanout. Retaining completed
IDs preserves idempotency but leaves metadata unbounded. Trusted callers and
truthful synchronization confirmations are assumed. Future work includes Ahmad's
backend/Compose integration, durable recovery/readiness, safe metadata retention,
fault-injection tests, and real replicated performance experiments. No backend
replication, authentication, or distributed transaction is claimed here.
