# Lab 2 Frontend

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

Compose is intentionally unchanged. Adding variables to a host `.env` file alone
does not inject them into the current Compose service. The Compose owner must
pass the new settings to Frontend when configuring replicas.

## Behavior and Step 2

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

**Until Step 2, cached price and stock can be stale under concurrent updates.**
There is no TTL or invalidation after purchases or Catalog updates. Disable
caching for experiments requiring fresh reads. Step 2 must address invalidation
and races with in-flight lookups, plus synchronization between replicas and any
Frontend processes. Catalog/Order replication and database work belong to the
other team member and are not implemented here.

Run all tests from the repository root:

```powershell
python -m unittest discover -s tests -v
```

Tests use mocked HTTP and temporary Lab 1 databases. They do not require backend
replicas or prove real container networking or replica/database consistency.

Verification on 2026-12-11: all 32 tests passed (14 existing tests and 18 new
Frontend tests). Coverage includes concurrent replica distribution, independent
counters, legacy single-replica settings, cache hits/misses and capacity bounds,
LRU eviction, disabled caching, raw response preservation, failure exclusion,
cache/replica logging, configuration validation, and no purchase retries.
