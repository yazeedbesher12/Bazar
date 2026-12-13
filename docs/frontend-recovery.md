# Frontend restart recovery, Phase 3

Recovery is opt-in through FRONTEND_RECOVERY_ENABLED=true. Legacy mode retains
its existing in-memory behavior. REST deployments must enable recovery on every
routable Frontend process. One Gunicorn worker with threaded handling and no
preloaded application is required, matching the existing Docker command.

## Configuration and startup

| Variable | Purpose |
| --- | --- |
| FRONTEND_RECOVERY_ENABLED | true enables protected lookup admission |
| FRONTEND_RECOVERY_DB_PATH | Exclusive persistent SQLite invalidation ledger |
| FRONTEND_SELF_URL | This Frontend's callback URL in Catalog membership |
| FRONTEND_CATALOG_PRIMARY_URL | Fixed Catalog primary URL |
| FRONTEND_CATALOG_REPLICATION_TOKEN | Catalog internal credential |
| FRONTEND_RECOVERY_TOKEN | Separate private Frontend callback/recovery credential |

Set the same FRONTEND_RECOVERY_TOKEN on the Catalog primary. Both credentials
must have at least 32 characters and differ. Keep them outside tracked files.
Use trusted internal networks and TLS across untrusted links. Each Frontend,
including a benchmark-only cache-disabled instance, needs its own persistent
ledger and callback URL. The ledger is process-locked to prevent multiple owners.

The process starts blocked, with a fresh UUID incarnation, no admission ticket
and an empty LRU. Its stable ledger UUID and pending/completed operation IDs are
loaded from SQLite. Begin and complete persist metadata before acknowledging.
These callbacks remain available while lookup admission is blocked.

After HTTP startup, explicitly POST /internal/frontend/recovery/register with
X-Frontend-Token. This bounded startup step is intentionally explicit. It does
not run an unbounded background recovery loop. Startup tooling must wait for
/ready to return 200 before admitting info traffic. /health remains liveness.
Failed registration returns a structured 503 and requires a later explicit retry.

## State machine and handshake

The admission states are blocked, registering and ready. Each registration
attempt gets a fresh ticket. Incarnation, ledger UUID, Frontend URL and ticket
must match every activation. A delayed response from another process or an older
ticket is rejected. Repeated registration after readiness is idempotent.

The fixed primary holds the same coordinator lock used for mutation admission
throughout reconciliation and activation. It authenticates the Frontend state,
pins the ledger UUID, verifies its configured peer identity and inspects both
durable operation histories. It restores known IDs through the existing begin
and complete handlers. Completed IDs retain duplicate-callback semantics.

Prepared operations restore blocks and require explicit Catalog recovery. Known
commit decisions can be finished using their stored envelopes. This replays
replication phases and never recomputes a business delta. Any unavailable peer,
conflicting envelope, unresolved preparation or disagreement retains the gate.

After both Catalog book/version snapshots and completed journals agree, and the
Frontend has no remaining pending or failed invalidations, the primary persists
an admission grant. It sends activation to the current incarnation. The Frontend
checks that grant directly with the primary before atomically opening admission.
The current incarnation and ticket are rechecked after network I/O. No SQLite
write transaction or cache lock spans an outbound handshake request.

Callbacks can arrive during recovery. Activation never erases a new block or
replaces live invalidation tracking. Registration clears the cache and advances
lookup generations. Generation checks and the gate reject old in-flight results.
CACHE_ENABLED=false uses the identical admission and invalidation checks.

## Endpoints

| Method and path | Authentication and purpose |
| --- | --- |
| GET /ready | Public readiness, 503 until admission; includes incarnation |
| GET /internal/frontend/recovery/state | X-Frontend-Token, inspect identity and tracked IDs |
| POST /internal/frontend/recovery/register | X-Frontend-Token, initiate bounded reconciliation |
| POST /internal/frontend/recovery/activate | X-Frontend-Token, validate and consume the current grant |
| POST /internal/catalog/frontends/register | X-Catalog-Token, serialized coordinator handshake |
| POST /internal/catalog/frontends/grant | X-Catalog-Token, verify durable incarnation-bound grant |
| POST /internal/catalog/frontends/resolve-orphan | X-Catalog-Token, explicit no-journal reconciliation |

Catalog registration/grant bodies contain exactly frontend_url, incarnation,
ledger_id and ticket. Read them from the authenticated Frontend state endpoint.
The orphan-resolution body adds operation_id. Existing begin/complete JSON bodies
and status semantics remain unchanged. In recovery mode these callback requests
also require X-Frontend-Token. Legacy callback authentication is unchanged.

## Begins without Catalog journals

A begin can succeed before Catalog preparation, including when its acknowledgement
is lost. The Frontend ledger preserves that pending ID across restart. It is not
forgotten merely because both book files currently agree. Registration refuses
admission until an operator resolves the orphan.

First inspect both Catalog operation lists and the Frontend recovery state.
Resolve journaled preparations with the existing explicit Catalog recover route.
For an ID absent from both journals, send the orphan-resolution request using
the current Frontend identity and ticket. The coordinator excludes writers,
requires matching fully completed journals and book/version snapshots, confirms
the ID is tracked by that Frontend, and durably records the no-mutation resolution
before sending rolled_back. It never rewinds book data. Repeat this request if
its acknowledgement is lost. Then retry Frontend registration.

Never send an arbitrary synchronized completion to bypass a recovery failure.
No pending state expires automatically. A replaced ledger UUID is rejected after
the coordinator has bound that Frontend. Restore the original ledger or perform
an explicitly reviewed offline migration with traffic quiesced. Storage rollback,
corruption and primary database loss require operator-led reconciliation.

## Deployment limits

The Phase 3 default protects info reads only. The final REST Docker deployment
enables FRONTEND_RECOVERY_PROTECT_ALL=true, protecting info, search and purchase
until admission. Authenticated callbacks remain reachable in both configurations.
A ready Frontend retains ordinary cache behavior during backend outages. Initial
readmission always requires coordinator evidence.

The Catalog's admission bindings and orphan decisions are durable primary-local
metadata. There is no automatic primary failover. All serving Frontends must be
in the configured callback membership. Histories remain unbounded for this lab.
There is no cross-service distributed transaction.

Phase 4 provides persistent Frontend ledger volumes, recovery credentials,
authenticated startup registration and readiness polling. Live-test and benchmark
administrative callbacks use the Frontend token. See the
[actual Docker verification](lab2-rest-docker-verification.md); separate-machine
recovery remains unverified. The Phase 3 evidence below retains its original scope.

During startup registration, reserve HTTP worker capacity for both the admin
request and callbacks, or quiesce external traffic until ready. The existing
forwarding limit alone reserves one worker during normal operation. Phase 4 must
verify callback capacity while registration itself occupies a worker.

## Phase 3 verification, 2026-12-13

The focused command python -m unittest tests.test_frontend_recovery -v passed
all 13 recovery tests in 195.751 seconds. The full command
python -m unittest discover -s tests -v discovered 130 tests in 807.533 seconds,
with 125 passed, five skipped and zero failures. The five external integration
tests require BAZAR_LIVE_CONFIG and were not configured in this phase. Existing
Frontend, Catalog, Order and Lab 1 assertions were preserved.

Coverage includes clean and repeated startup, authenticated callbacks during
recovery, prepared/committed/partially applied operations, lost begin and complete
acknowledgements, unavailable Catalogs, incarnation/ticket rejection, lost ledger
identity, disabled caching, concurrent purchase forwarding and lookups, and
generation rejection of pre-registration responses. Tests used actual host
processes, independent temporary Catalog databases and real HTTP fault proxies.
The purchase case also used both independent REST Order processes.

Python compilation and git diff --check passed. The prior design PDF SHA-256
remains 132ff389a3a31683df4141aa19a6e0ce9b0d3cd724f30d546c8196a793a703c6.
Historical benchmark files were preserved. Test transcripts are at
%TEMP%/bazar-phase3-new.log and %TEMP%/bazar-phase3-full.log. Docker and
separate-machine execution were not performed.

## REST Docker admission, Phase 4

compose.rest.yaml enables FRONTEND_RECOVERY_PROTECT_ALL=true. In this optional
deployment mode, search and purchase forwarding also return 503 before admission.
Health and authenticated internal callbacks remain reachable. The Phase 3
default still protects info only. Docker uses eight worker threads with three
outbound slots, reserving capacity for registration and callback traffic.
