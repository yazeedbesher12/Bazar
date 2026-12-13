# Catalog REST replication, Phase 1

This protocol is used by the final compose.rest.yaml deployment. Phase-specific
test counts and deferred-work statements below are historical checkpoints;
Order replication, Frontend recovery and Docker integration are now implemented.
See the [current execution guide](lab2-execution.md).

This opt-in mode gives each Catalog one local SQLite file and exchanges all
replication messages over HTTP. The existing legacy mode remains available for
earlier fixtures. REST mode rejects CATALOG_PRIMARY_PATH and CATALOG_MIRROR_PATH.

## Configuration

| Variable | Primary | Secondary |
| --- | --- | --- |
| CATALOG_REPLICA_ROLE | primary | secondary |
| CATALOG_REPLICA_ID | catalog1 | catalog2 |
| CATALOG_PEER_ID | catalog2 | catalog1 |
| CATALOG_SELF_URL | http://catalog1:5001 | http://catalog2:5001 |
| CATALOG_PEER_URL | http://catalog2:5001 | http://catalog1:5001 |
| CATALOG_DB_PATH | File in its exclusive volume | File in a different exclusive volume |
| CATALOG_REPLICATION_EPOCH | Fixed deployment identifier | Same identifier |
| CATALOG_REPLICATION_TOKEN | Private random value of at least 32 characters | Same private value |
| CATALOG_FRONTEND_URLS | Every routable Frontend | Same callback membership |

Each node persists its membership and exclusively locks its local database for
one process with threaded request handling. A peer must have the opposite role
and exactly the configured IDs, URLs and epoch. The secondary verifies messages
against the fixed primary journal. There is no automatic promotion. Restrict
internal endpoint access and use TLS across untrusted networks.

The Catalog Dockerfile includes the module. Phase 1 leaves Compose on its prior
topology. Run python -m unittest tests.test_catalog_rest_replication -v for the
isolated process tests.

## Public behavior

Search, info and update keep their paths and response bodies. Info compares
local/peer snapshots and fails with consistency_unavailable when replication is
unresolved. Search contains only immutable IDs and titles.

The secondary forwards public writes once with the same operation ID. Commands
normalize prices into integer cents and use canonical JSON SHA-256 fingerprints.
Conflicting reuse returns 409. Writes return Idempotency-Key, including uncertain
responses. Completed replays check peer agreement and its durable receipt.
Unfinished replays return 503 and require explicit recovery.

The primary admits one coordinator operation at a time. Concurrent arrivals may
receive 503 before admission so request threads remain available for replication.
Existing Order behavior conservatively records unknown and performs no automatic
decrement retry. Journal records do not expire.

## Internal protocol

All internal requests require X-Catalog-Token.

| Method and path | Purpose |
| --- | --- |
| GET /internal/catalog/snapshot | Membership, local versioned books, sequence and blocked IDs |
| GET /internal/catalog/operations | Ordered durable journals |
| GET /internal/catalog/operations/{id} | Immutable envelope and phase |
| POST /internal/catalog/coordinate | Primary admission for operation_id and command |
| POST /internal/catalog/prepare | Secondary stages a matching primary journal |
| POST /internal/catalog/operations/{id}/committed | Record durable commit decision |
| POST /internal/catalog/operations/{id}/applied | Apply stored result transactionally |
| POST /internal/catalog/operations/{id}/verified | Verify matching applied records |
| POST /internal/catalog/operations/{id}/done | Record callback completion |
| POST /internal/catalog/operations/{id}/recover | Primary explicitly resumes the operation |

The command contains exactly book_id, delta and cents. Preparation validates the
canonical envelope, global sequence, expected version and complete before row.
Later phase requests use the stored envelope and contain no business delta.
Unknown/out-of-order transitions conflict. Duplicate phases return their durable
state. Acknowledgements are checked through subsequent journal inspection.

The durable progression is prepared, committed, applied, verified, done.
Frontend begin acknowledgements precede preparation and book changes. Both
replicas prepare before the primary persists its commit decision. The secondary
records that decision, then each database applies the stored after row. Local
book/version changes and applied state share one short SQLite transaction.
No SQLite write transaction spans an outbound HTTP call.

Both complete book snapshots and operation envelopes must agree before
synchronized completion. A verified business rejection leaves inventory and
version unchanged and reports rolled_back. Separate SQLite commits can occur at
different times. This is a blocking replication protocol with independent local
transactions. Snapshot disagreement can conservatively block other info requests
as well as the affected book.

## Recovery and limits

Inspect both journals by ID, resolve the transport/storage fault, then POST
/internal/catalog/operations/{id}/recover to the primary with the internal token.
Recovery re-establishes callback blocks and replays stored protocol phases. It
never recomputes or resubmits the quantity delta. Committed decisions roll forward.
Recovery remains idempotent after process restarts.

A lost begin acknowledgement before preparation can leave a Frontend block with
no Catalog journal. No book mutation has started. Resolve that block through the
existing operator reconciliation contract. Recovery refuses unknown operation IDs.

Frontend restart admission and independent Order persistence were added in
Phases 2-3. Keep restarted Frontends outside lookup traffic until reconciliation.
Health is liveness. Direct Catalog info checks the peer, including after restart.
Peer outages conservatively stop info and writes.

Initialization adds local version/journal tables and missing seeds without
overwriting existing values. Both databases must contain equal records before
write admission. Automatic snapshot import and divergent-data repair are outside
Phase 1. Legacy receipts remain in their original operations table and are not
automatically imported into the REST journal. The primary refuses to execute a
known legacy operation ID again and detects conflicting command reuse. Migration must explicitly map old
operation history or establish a new deployment boundary with fresh IDs and no
delayed legacy requests. Never run legacy writers against REST-owned databases.

Pinned membership, the primary journal, peer role checks and the local process
lock enforce the fixed topology for trusted configured nodes. Membership changes
require operator fencing. There is no election or cross-service distributed
transaction. Storage loss and corrupt journals need operator-led recovery.

Historical benchmark directories retain their original scope. Phases 2-5 add
independent Order replication, exclusive backend volumes and fresh REST performance
measurements. Multi-machine verification remains outstanding.

## Phase 1 verification

The final local command was python -m unittest discover -s tests -v.
It discovered 101 tests in 134.827 seconds, with 96 passed, five skipped and
zero failures. All 17 new Catalog tests used two independently launched Catalog
processes, separate temporary databases, a real Frontend process and an HTTP
fault proxy. They cover preparation and application acknowledgement loss,
partial application, durable commit recovery, process restarts, cache blocking,
concurrent writes, replay/conflicts, role misconfiguration and legacy receipt
protection. Existing behavioral assertions were retained.

The five skipped tests require BAZAR_LIVE_CONFIG for an external replicated
deployment. No Docker deployment or multi-machine verification was performed
in this phase. Python compilation and git diff --check passed. The detailed
local transcript is at %TEMP%/bazar-catalog-phase1-verification.log.

## Frontend admission integration, Phase 3

The primary supports authenticated registration, durable grants and explicit
orphan resolution under /internal/catalog/frontends. Set
FRONTEND_RECOVERY_TOKEN to the credential used by every recovery-enabled
Frontend. Their begin/complete callbacks retain their JSON contract and add
X-Frontend-Token authentication. Registration holds the existing mutation
coordinator lock while verifying both replicas and durable operation histories.
Prepared operations remain blocked. Existing commit decisions can be finished
from their stored results before readmission. A begin without a journal requires
explicit reconciliation and is retained by the Frontend's durable ledger.
See [Frontend recovery](frontend-recovery.md) for the incarnation handshake,
readiness gate and exact operator procedure. Phase 1 verification above remains
its historical test record.
