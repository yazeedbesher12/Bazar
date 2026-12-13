# Independent Order REST replication, Phase 2

This protocol is used by the final compose.rest.yaml deployment. Phase-specific
test counts and Compose statements below record the Phase 2 checkpoint. See the
[current execution guide](lab2-execution.md) for final Docker configuration.

This opt-in mode runs one fixed primary and one secondary, each owning a local
SQLite file. Both accept the existing purchase route. The secondary forwards
coordination to the pinned primary over HTTP. The primary owns attempt IDs and
replicates immutable events and their attempt projections to the secondary.
No database file is shared or attached. Legacy configuration remains supported.

## Configuration

| Variable | Primary | Secondary |
| --- | --- | --- |
| ORDER_REPLICA_ROLE | primary | secondary |
| ORDER_REPLICA_ID | order1 | order2 |
| ORDER_PEER_ID | order2 | order1 |
| ORDER_SELF_URL | http://order1:5002 | http://order2:5002 |
| ORDER_PEER_URL | http://order2:5002 | http://order1:5002 |
| ORDER_DB_PATH | File in an exclusive local volume | File in another exclusive local volume |
| ORDER_REPLICATION_EPOCH | Fixed deployment identifier | Same identifier |
| ORDER_REPLICATION_TOKEN | Private random value of at least 32 characters | Same private value |
| CATALOG_URL | Phase 1 Catalog endpoint for info/decrement | Phase 1 Catalog endpoint |
| ORDER_CATALOG_PRIMARY_URL | Primary Catalog URL for journal inspection | Same Catalog primary URL |
| ORDER_CATALOG_REPLICATION_TOKEN | Catalog's internal token | Same Catalog token |

Order and Catalog internal credentials must differ. Both are supplied externally
and excluded from source control. Limit internal access to trusted callers and
use TLS across untrusted networks. Identity, roles, peer URLs and epoch are
pinned in each database. Role changes require operator fencing and offline
migration. Each node exclusively locks its local database for one process with
threaded HTTP handling. There is no automatic promotion.

Phase 2 packages the module in the Order image but leaves Compose unchanged.
The new process tests start two REST Catalogs, two REST Orders, one Frontend and
HTTP fault proxies, using four temporary independent database files.

## Public routes and idempotency

POST /purchase/{book_id} keeps its existing empty body, optional 32-character
lowercase hexadecimal Idempotency-Key, status codes and receipt format. Order
generates an ID when omitted. Distinct requests without a shared key represent
distinct purchases. Both replicas log their ingress attempt ID for round-robin
verification. Frontend cache and routing code are unchanged.

The primary atomically persists attempt ownership. A canonical SHA-256 request
fingerprint covers attempt ID, book ID and quantity one. Conflicting reuse
returns 409. Existing attempts are never dispatched again. Known completed and
failed records replay their response after replica agreement. Pending and unknown
records return outcome_unknown. Concurrent admission can return 503, leaving
worker capacity available for replication requests.

GET /attempts/{id} compares both event histories and attempt projections before
returning the existing public attempt format. During disagreement it returns 503.
Authenticated local inspection remains available for diagnosis. Missing-book
preflight preserves the existing 404 behavior without creating an attempt.

## Durable event protocol

Each event has a global sequence, per-attempt version, request fingerprint,
previous-event hash, phase and complete attempt record. Events and the local
attempt projection are written in one SQLite transaction. Replication checks
the pinned primary journal, sequence continuity, version continuity, immutable
attempt identity and allowed state transitions. Duplicate messages return the
original event and cannot overwrite newer projections. Conflicting messages
return 409. No outbound HTTP call holds a SQLite write transaction.

The purchase progression is reserved/pending, dispatch/pending, then an outcome
of completed, failed or unknown. Unknown can later resolve to completed or failed.
Terminal outcomes remain immutable.

1. Confirm Order replica agreement and validate Catalog info.
2. Persist and replicate the reserved pending attempt.
3. Persist and replicate dispatch intent.
4. Send one Catalog PATCH with quantity_delta=-1 and the attempt ID as its
   Idempotency-Key. Disable redirects and automatic retries.
5. Persist and replicate the outcome. Return 201 only after matching durable
   event and attempt records have been confirmed on both Orders.

## Authenticated internal endpoints

All endpoints require X-Order-Token.

| Method and path | Purpose |
| --- | --- |
| GET /internal/order/snapshot | Membership, ordered events and attempt projections |
| GET /internal/order/events/{sequence} | Inspect one immutable event |
| GET /internal/order/attempts/{id} | Inspect local record and latest event during uncertainty |
| POST /internal/order/events | Secondary accepts a matching primary event |
| POST /internal/order/coordinate | Primary coordinates attempt_id and book_id |
| POST /internal/order/attempts/{id}/recover | Primary explicitly synchronizes and reconciles an attempt |

Recovery and coordinate endpoints return an internal body/status envelope.
Its HTTP 200 acknowledges the control request. Inspect the enclosed status to
determine the purchase outcome. Internal inspection never dispatches a decrement.

## Failure and recovery

An unavailable peer before admission causes no Catalog decrement. Lost reserved
or dispatch acknowledgements also prevent dispatch. A crash after dispatch intent
is inherently ambiguous, even when the network call had not actually started.
Replaying a public purchase never resolves that uncertainty by sending another
decrement.

After restoring the peer, POST the attempt's recover endpoint on the primary.
Recovery first synchronizes the primary event prefix, validating acknowledgements
and both projections. It never sends a Catalog PATCH.

For a reserved attempt with no dispatch intent, recovery safely closes the
attempt as failed/service_unavailable. For a dispatched or unknown attempt, it
queries Phase 1's authenticated Catalog operation journal by the same ID. A
matching done operation supplies the committed result or confirmed rejection.
A missing record, unreachable Catalog or unfinished operation provides no proof
of failure. The attempt stays uncertain. Resolve unfinished Catalog replication
through its explicit recovery first, then recover Order again.

If Catalog succeeds but Order finalization fails, a local completed projection
can coexist with a pending peer projection. Public inspection and purchase replay
fail closed until synchronization. The provisional local record is available
through authenticated inspection. After acknowledgement loss, a fresh agreement
check can establish that both records were durably stored.

## Limits and historical evidence

This is fixed-primary replication with two required durable copies. A peer
outage reduces availability, and synchronization uses full histories suitable
for the small lab dataset. Events are retained without expiry. A pending
dispatch with no Catalog journal can remain unknown indefinitely. Operator
reconciliation is required. Health reports process liveness.

Existing legacy attempts remain intact. REST mode refuses to dispatch a known
legacy attempt without a migrated event history. Existing divergent ledgers need
explicit offline reconciliation. Never mix legacy and REST writers on one file.

There is no cross-service distributed transaction. Phases 3-5 add Frontend restart
admission, independent-volume Compose wiring and fresh REST benchmark evidence.
Multi-machine verification remains outstanding. Earlier benchmark evidence
retains its historical meaning and is preserved.

## Phase 2 verification

The complete command python -m unittest discover -s tests -v ran 116 tests
in 263.811 seconds, with 111 passed, five skipped and zero failures. This
included 15 new Order host-process tests and all existing Catalog and legacy
behavioral tests. One additional process regression test for a post-dispatch
replication conflict passed separately in 8.096 seconds. There are now 16 new
Order tests. The five external live tests require BAZAR_LIVE_CONFIG and were
not configured for this phase.

The process tests verified four separate backend SQLite files, purchase ingress
at both Orders, Frontend round robin and cache freshness, matching attempt
records, concurrent purchases, replay/conflicts, unavailable peers, event replay,
lost acknowledgements, process restart recovery and Catalog partial application
followed by explicit Catalog and Order reconciliation. A fault proxy counted
business PATCH requests to confirm that recovery sent no additional decrement.

Python compilation and git diff --check passed. Detailed transcripts are at
%TEMP%/bazar-order-phase2-full.log and %TEMP%/bazar-order-phase2-conflict.log.
These are host-process results. Docker and multi-machine execution were not run.

## REST Docker admission capacity, Phase 4

ORDER_COORDINATOR_CAPACITY defaults to one and can be set to two. The second
slot queues one caller behind the fixed primary's lock. Processing remains
serialized and dispatch is still once per attempt. Further callers receive 503.
The REST Docker configuration uses two slots and eight worker threads so the
two purchase workers in the existing live test can finish without consuming all
replication callback capacity.
