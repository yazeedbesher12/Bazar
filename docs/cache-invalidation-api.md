# Frontend cache invalidation API

This contract was introduced in Lab 2 Step 2. The final REST Catalog coordinator
implements it around every mutation and replica synchronization. Recovery-enabled
Frontends persist callback state and require authentication; see the Phase 3
section below. The JSON request and response contract remains unchanged.

## Required sequence

For **every** book mutation (price change, restock, purchase stock decrement,
or any other change to the lookup record):

1. The Catalog update coordinator generates a unique operation ID, for example
   `uuid.uuid4().hex`. Retain it across retries of the same operation. Separate
   concurrent logical updates must use different IDs. One coordinator owns each
   logical update, including synchronization of all its participating replicas.
2. Before making any database change, send the begin request to Frontend. Wait
   for HTTP 200 with the expected book/operation ID and a `pending` status
   (`failed` is possible when resuming an earlier failed operation). If begin
   cannot be acknowledged, do not start the write. A duplicate begin reporting a
   terminal status means the operation already finished; do not execute it again.
3. Frontend atomically evicts that book, advances its lookup generation, and
   registers the pending update **before** returning the acknowledgement. New
   lookups for this book return 503. Old in-flight responses cannot be admitted
   to the cache or returned successfully if invalidation overtakes their final
   generation check. Other books continue operating normally.
4. Catalog updates and synchronizes **all replicas eligible for Frontend lookup
   routing**. Coordinate concurrent mutations so that a completion acknowledgement
   is truthful: Frontend does not serialize database writes or resolve conflicting
   replica values. Do not interpret one replica's local commit as synchronization.
5. After every relevant replica agrees on the committed state, send completion
   with `outcome: "synchronized"`. If the update fails, report `failed` and keep
   it unresolved, or safely restore a consistent state on every relevant replica
   before reporting `rolled_back`. Rollback must preserve any other committed
   concurrent updates rather than blindly restoring an older snapshot.
6. Frontend releases only this operation's block. Once **all** operations for
   the book are terminal, subsequent lookups may use Catalog and populate the
   cache again. Responses fetched before invalidation are still rejected even
   after completion. An invalidated old cache entry is never restored.

Send requests directly to the applicable Frontend process; for the existing
single-process deployment the base URL is `http://frontend:5000` inside the
service network. New Compose variables and replica DNS names remain the Compose
owner's responsibility. Frontend makes no callbacks to Catalog while handling
these endpoints and never holds its cache lock during outbound HTTP. Catalog
should send begin before taking database write locks and must have enough request
handling capacity for lookups already in flight; do not design a callback cycle
that waits on the same occupied backend thread.

## Common request rules

- Method: `POST`. Content type: `application/json`.
- `book_id` is an integer from 1 through 9223372036854775807.
- `operation_id` is a string of exactly 32 lowercase hexadecimal characters.
  IDs are globally unique across books within the Frontend process lifetime.
- JSON must be an object with exactly the documented keys; extra keys are
  rejected. Malformed JSON, wrong content type, invalid fields, and unsupported
  outcomes return HTTP 400 with `invalid_input`.
- There are no new environment variables. `CACHE_ENABLED=false` disables storing
  lookup responses but **does not disable** invalidation, blocking, or generation
  checks. Existing replica lists, LRU capacity, round robin, public search/info/
  purchase routes, and purchase no-retry behavior are preserved.

## Begin an update

`POST /cache/updates/{book_id}/begin`

Request for book 1:

```json
{"operation_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
```

HTTP 200 response for a new operation:

```json
{
  "book_id": 1,
  "operation_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "status": "pending",
  "pending_updates": 1,
  "lookups_blocked": true
}
```

`pending_updates` counts unresolved operations for this book, including failed
ones. A second distinct operation increases it; a duplicate does not. Begin
removes a cached entry even when no update existed before. It does not contact
Catalog or change a database. The acknowledged removal and block are atomic with
respect to cache reads and insertion.

Replaying begin for an active/failed operation returns its current state without
adding another block or advancing the generation. Replaying begin for a terminal
operation returns the terminal state; it does not evict newly cached data or
reopen the operation. Treat terminal status as an acknowledgement that this ID
already finished, never as permission to repeat a write.

## Complete or report failure

`POST /cache/updates/{book_id}/complete`

Successful synchronization request:

```json
{"operation_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","outcome":"synchronized"}
```

HTTP 200 response when no other operation remains:

```json
{
  "book_id": 1,
  "operation_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "status": "synchronized",
  "pending_updates": 0,
  "lookups_blocked": false
}
```

Safe rollback request:

```json
{"operation_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","outcome":"rolled_back"}
```

The response has the same fields with `status: "rolled_back"`. The block for
this operation is released because Catalog confirms every relevant replica is
safe for reads. A rollback on only one replica is not sufficient.

Failed/uncertain update request:

```json
{"operation_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","outcome":"failed"}
```

HTTP 200 acknowledgement:

```json
{
  "book_id": 1,
  "operation_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "status": "failed",
  "pending_updates": 1,
  "lookups_blocked": true
}
```

`failed` is **nonterminal**. Later, the coordinator may resolve the same ID by
confirming synchronization or safe rollback. The pending operation never expires
automatically. Returning HTTP 200 here acknowledges failure reporting; it does
not mean the database update succeeded or lookups were unblocked.

If two operations overlap, completing the first returns `pending_updates: 1`
and `lookups_blocked: true`. The second must also resolve before reads resume.
Repeated terminal completion with the same outcome returns 200 without changing
state. It cannot release another operation's block. A different outcome after a
terminal completion returns 409 and leaves state unchanged. Duplicate response
counts reflect current pending operations, so response bodies can vary safely.

## Lookup behavior during uncertainty

`GET /info/{book_id}` returns HTTP 503 with `Retry-After: 1` when the book has
pending operations, or when an in-flight lookup's generation became obsolete:

```json
{
  "error": {
    "code": "consistency_unavailable",
    "message": "Book temporarily unavailable while catalog consistency is uncertain."
  }
}
```

Blocked new lookups do not call Catalog or consume a round-robin turn. An
in-flight lookup already consumed a turn; its stale response is discarded
without retrying. Generation checks apply to both successful and error responses
(an old 404 can also become obsolete). Cache hits and final response admission
are ordered against invalidation under the same lock. A lookup admitted before
begin is logically earlier and can still arrive at its client later because
network delivery is outside Frontend's lock. Already delivered responses cannot
be recalled; this protocol does not promise network delivery ordering.

Search is uncached and continues forwarding; the existing search contract
returns book IDs/titles, not cached price or quantity. Purchases continue through
Order without cache access or automatic retry. Catalog must wrap the actual stock
decrement in this protocol; Frontend does not infer database completion from a
purchase receipt. Clients may retry a lookup after the temporary 503, but must
not automatically repeat a purchase with an unknown outcome.

## Errors and recovery

All protocol errors use the existing `{"error":{"code":...,"message":...}}`
envelope. No error below changes tracked update state.

| HTTP | Code | Meaning and action |
| --- | --- | --- |
| 400 | `invalid_input` | Correct the request body or book ID; do not assume begin succeeded. |
| 404 | `update_not_found` | Completion ID was never begun in this process, or state was lost on restart. Reconcile the deployment before serving reads. |
| 409 | `update_conflict` | ID belongs to another book, or completion contradicts an already terminal outcome. Investigate; do not manufacture a new ID to bypass the block. |
| 503 | `consistency_unavailable` | Lookup blocked or overtaken by invalidation; retry the lookup later. |

Noninteger/negative path IDs or unknown routes use the existing 404 `http_error`
response; unsupported methods use the existing 405 `http_error` response.

Example unknown completion response, HTTP 404:

```json
{"error":{"code":"update_not_found","message":"Update operation not found."}}
```

Example conflicting completion response, HTTP 409:

```json
{"error":{"code":"update_conflict","message":"Update operation conflicts with its recorded state."}}
```

If a begin/complete acknowledgement is lost, retry the **same endpoint, book ID,
operation ID, and outcome**. These protocol requests are idempotent within a
process lifetime. Never retry the database mutation merely because an HTTP
acknowledgement was lost. If a coordinator crashes after begin, the book remains
blocked until a recovery coordinator reconciles all replicas and completes that
same operation. Failed synchronization, unknown write outcomes, or partial
rollback must keep the block in place. There is no timeout-based automatic
unblocking and no distributed transaction implemented here.

## Historical Step 2 limitations

The following list records the original checkpoint. The final REST deployment
implements backend callbacks, authenticated fanout, durable invalidation tracking
and restart admission as described below. Unbounded history and single-worker
requirements still apply; do not apply legacy restart behavior to REST mode.

- **Backend integration is required.** Until Catalog calls begin before every
  mutation and complete after actual convergence, cached data can still become
  stale. Frontend trusts the coordinator's outcome; it cannot verify databases.
- Cache entries, generations, pending operations, completed-ID records, and
  round-robin counters are process-local. The existing one-worker threaded
  Gunicorn setup shares one state. With multiple workers/Frontend instances,
  a callback to one process does not invalidate the others. Sticky routing alone
  is not a consistency solution. Add shared/durable coordination or acknowledged
  fanout to every serving process before scaling.
- **Restart loses pending and completed state.** An empty cache after restart
  does not prove Catalog replicas agree. Health is only process liveness.
  Keep Frontend out of lookup traffic until the backend coordinator has replayed
  unresolved begins and reconciled replica state. A fresh process cannot detect
  unfinished operations by itself. Complete requests for lost IDs return 404;
  replay begin before resuming recovery, and never repeat an already committed
  mutation merely to rebuild Frontend tracking. If all replicas are known safe,
  recovery can register and complete the operation without repeating the write.
- Completed IDs and touched-book generations are intentionally retained without
  TTL to handle arbitrarily delayed duplicates and responses. LRU capacity bounds
  only book response entries. Add a durable, safely bounded deduplication policy
  in Step 3; blindly expiring unresolved operations or generation records is unsafe.
- Endpoints inherit the lab's existing lack of authentication. They must be
  reachable only by trusted service callers; an incorrect or unauthorized begin
  can block a book, and a false completion can undermine consistency. Deployment
  access controls and coordinator recovery/observability remain integration work.
- This implementation never holds cache locks during HTTP, waits for a database
  transaction, retries purchases, or synchronizes backend databases. Test real
  container networking, crash recovery, replica divergence, purchase-driven
  updates, and overlapping writes with the Catalog team in Step 3.

## Verification

Run from the repository root:

```powershell
python -m unittest discover -s tests -v
```

Tests use mocked HTTP, thread events for deterministic race ordering, and the
existing Lab 1 temporary-database harness. They cover eviction before begin
acknowledgement, lookup blocking, post-completion fresh reads, overlapping
operations, duplicate requests, safe rollback, failed/incomplete updates, delayed
success/error responses, cache-disabled consistency, and the original round robin,
LRU, public API, and purchase failure behavior. They do not prove real replica
synchronization or deployment recovery.

Verified on 2026-12-11: **52 tests passed** (14 Lab 1, 18 Step 1 Frontend, and
20 Step 2 consistency tests), with no failures or skips. `git diff --check` passed.


## Backend integration status, 2026-12-12

Catalog now executes this contract around every supported mutation and confirms
both SQLite book files before synchronized completion. Earlier descriptions of
missing backend callbacks refer to the Step 2 checkpoint. The protocol and its
restart limitations are retained. See [backend integration](lab2-backend.md).

## REST deployment recovery, Phase 3

Recovery-enabled Frontends durably record begin/complete state before
acknowledging and start with protected info reads blocked. The existing request
bodies and idempotency rules remain intact. These callbacks require
X-Frontend-Token when FRONTEND_RECOVERY_ENABLED=true. Catalog REST callbacks
send that header using FRONTEND_RECOVERY_TOKEN. Legacy behavior is unchanged.

A fixed-primary handshake checks both Catalog replicas and their journals,
restores tracked IDs and grants admission to a specific Frontend incarnation
and registration ticket. Begins without Catalog journals remain pending across
restart and require explicit coordinator reconciliation. No timeout clears them.
See [Frontend recovery](frontend-recovery.md) for configuration, endpoints,
startup registration and manual recovery. The earlier process-local restart
limitations above describe legacy deployments.
