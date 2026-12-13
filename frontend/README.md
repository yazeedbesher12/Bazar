# Lab 2 Frontend

The current independent REST deployment uses compose.rest.yaml, durable
[restart admission](../docs/frontend-recovery.md), and authenticated callbacks.
See the [execution guide](../docs/lab2-execution.md). The implementation plan
below records the original Frontend development checkpoint.

## Design and implementation plan

Keep the existing Flask routes, response validation, raw JSON forwarding, error
sanitization, timeouts, and no-retry purchase behavior. Use independent locked
round-robin selectors for Catalog and Order, and a locked `OrderedDict` LRU cache
for validated successful `/info/<id>` responses. Store immutable JSON bytes so
cache hits preserve the original response exactly. Locks protect local state;
they are never held during HTTP calls. An external cache or proxy would add
unnecessary infrastructure and would conflict with the in-Frontend requirement.

Implementation checklist:

- [x] Add mocked HTTP tests and observe failures for missing Lab 2 behavior.
- [x] Implement replica configuration, independent selection, and selection logs.
- [x] Implement configurable lookup caching, LRU eviction, and cache event logs.
- [x] Run new tests and the entire existing suite; review the final diff.

## Configuration

Set these variables in the **Frontend process/container environment** at startup:

| Variable | Default | Meaning |
| --- | --- | --- |
| `CATALOG_URLS` | unset | Comma-separated Catalog replica URLs, in selection order. |
| `ORDER_URLS` | unset | Comma-separated Order replica URLs, in selection order. |
| `CATALOG_URL` | `http://localhost:5001` | Legacy fallback when `CATALOG_URLS` is unset or blank. |
| `ORDER_URL` | `http://localhost:5002` | Legacy fallback when `ORDER_URLS` is unset or blank. |
| `CACHE_ENABLED` | `true` | Enable lookup caching; accepts true/false, 1/0, yes/no, on/off. |
| `CACHE_CAPACITY` | `128` | Positive integer maximum number of cached books. |

Example replica lists: `CATALOG_URLS=http://catalog1:5001,http://catalog2:5001`
and `ORDER_URLS=http://order1:5002,http://order2:5002`. Use the actual service DNS
names supplied by the teammate managing replicas. Nonempty lists take precedence
over legacy URLs. Malformed lists, booleans, and capacities fail at startup.

The original Frontend checkpoint left Compose unchanged. The current REST files
explicitly inject replica lists, recovery configuration and callback credentials.
A host `.env` file alone does not inject settings into a container.

## Lookup behavior and update coordination

Each forwarded request consumes one turn from its service's selector. Search
and lookup misses share Catalog's sequence; purchases use Order's independent
sequence. Cache hits do not contact a backend or advance either selector.
There are no automatic retries or failover attempts, including for purchases.

Only validated HTTP 200 lookup responses are cached, including price and stock
(`quantity`). Search results, purchases, errors, and updates are never cached.
Concurrent misses may make duplicate reads; no lock is held across network I/O.
Logs include `CACHE HIT`, `CACHE MISS`, `CACHE EVICTION`, and selected replica URLs.
Existing request/result/error logs remain in place.

The cache and selectors are process-local, shared by Gunicorn threads. The
existing single-worker configuration is retained; multiple workers would each
have their own cache and round-robin sequence. Restarting clears local state.

Step 2 adds `POST /cache/updates/<book_id>/begin` and
`POST /cache/updates/<book_id>/complete`. Begin removes cached data and blocks
lookups before acknowledging. A book remains blocked until all pending operations
are confirmed synchronized or safely rolled back. Failed or incomplete operations
stay blocked without a timeout. Generation checks reject obsolete in-flight
responses even if an update completes before the response arrives. These checks
also apply when `CACHE_ENABLED=false`. Blocked/obsolete lookups return a structured
503 with code `consistency_unavailable` and `Retry-After: 1`.

See [the Catalog integration contract](../docs/cache-invalidation-api.md) for
complete JSON examples, idempotency rules, failure recovery, and restart limits.
The Frontend endpoints do not perform database writes or verify replica agreement.
Catalog calls them around **every** stock/price mutation, including purchase
decrements, and confirms synchronization before completing an operation. The
original Step 2 checkpoint left Catalog, Order and Compose unchanged; the final
REST deployment now implements this integration.

Subsequent phases integrated real Catalog replicas, callback fanout and durable
restart tracking. Completed operation IDs have no expiration or size bound.

Run all tests from the repository root:

```powershell
python -m unittest discover -s tests -v
```

Tests use mocked HTTP and temporary Lab 1 databases. They do not require backend
replicas or prove real container networking or replica/database consistency.

Step 1 verification on 2026-12-11: all 32 tests passed (14 existing tests and 18
Frontend tests). Coverage includes concurrent replica distribution, independent
counters, legacy single-replica settings, cache hits/misses and capacity bounds,
LRU eviction, disabled caching, raw response preservation, failure exclusion,
cache/replica logging, configuration validation, and no purchase retries.

Step 2 adds deterministic tests in `tests/test_frontend_consistency.py`, using
thread events to pause Catalog responses while invalidation and completion run.
They exercise overlapping operations, duplicates, safe rollback, failed and
incomplete updates, obsolete success/error responses, cache-disabled consistency,
and preservation of unrelated request behavior. Run the full suite with the
command above.

Step 2 verification on 2026-12-11: **52 tests passed**, including all 32 existing
tests and 20 new consistency tests. `git diff --check` also passed. No live backend
replicas or Docker containers were needed or tested.

Step 3 adds [real-HTTP tests, benchmark tooling, and final documentation](../docs/lab2-execution.md).
See [the final independent REST measurements](../docs/lab2-results.md) and
[Docker verification](../docs/lab2-rest-docker-verification.md) for current evidence.


## Historical shared-storage status, 2026-12-12

The earlier backend implemented the callback contract with two Catalog files
coordinated on one host and two Orders sharing a ledger. The final REST
implementation replaces that shared storage with four exclusive databases,
authenticated synchronization and durable Frontend recovery. Current instructions
are in [execution](../docs/lab2-execution.md), [recovery](../docs/frontend-recovery.md)
and [results](../docs/lab2-results.md).
