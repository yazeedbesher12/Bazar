# Lab 2 backend integration

This is the historical shared-storage implementation and runbook. The final
deployment uses [independent Catalog REST replication](catalog-rest-replication.md),
[independent Order REST replication](order-rest-replication.md) and
[durable Frontend recovery](frontend-recovery.md). Use compose.rest.yaml and
the [current execution guide](lab2-execution.md). Do not apply this document's
shared-file configuration to REST-owned databases.

## Storage and coordination

Run both Catalog processes on one Docker host. Each serves lookups and searches
from its own SQLite file. Both mount the same local named volume at the same
absolute path, open the primary first, attach the mirror second, and serialize
writes with SQLite `BEGIN IMMEDIATE`. Book comparisons, the nonnegative stock
and integer overflow guards, both updates, verification of the final rows, and
the operation receipt share one transaction. The primary stores the receipts.
Both files require DELETE rollback journals and FULL synchronous writes.
Keep the journals beside the databases on storage that supports SQLite file
locking and durable flushes. Network filesystems and multi-host writes are
outside this configuration.

Start or migrate the topology before admitting traffic. Initialization inserts
missing seed IDs and copies existing rows, including custom titles, stock, and
prices, into a new mirror using SQL in a transaction. Existing divergent
catalogs cause startup to fail. Never start a legacy single-file writer against
the same volume while the replica pair is serving. The first four books keep
their original topics. The assignment leaves topics unspecified for the new
titles. Books 5 and 6 use **computer science**, and book 7 uses **regional
interest**. New rows use the original ten-copy, 10.00 seed defaults.

## Mutations, purchases, and recovery

- `PATCH /update/{book_id}` accepts the original JSON and an optional
  `Idempotency-Key` of 32 lowercase hexadecimal characters. Catalog generates
  a UUID when omitted and returns the key in the response header for a processed
  mutation, including an uncertain outcome. Supply a key before sending if the
  caller needs to identify the operation after losing its response.
- Both Catalogs send the existing begin/complete JSON to every process in
  `CATALOG_FRONTEND_URLS`. Each acknowledgement must match the ID, book, state,
  pending count, and blocked flag. All begins precede the write transaction.
  The coordinator sends synchronized after commit, or rolled_back for a
  verified business rejection. Failed synchronization leaves acknowledged
  begins pending or failed. If completion reaches just one Frontend, its reads
  can safely resume because the database commit already succeeded. Other
  Frontends retain their blocks. Lost transport acknowledgements get one retry
  of the identical callback.
- Same-key PATCH replays check current replica agreement and return the recorded
  result. Reuse with a different book or mutation conflicts. Keep the receipts
  for as long as old requests might be replayed. Terminal Frontend state without
  a Catalog receipt cannot authorize a write. Logs include book and operation
  IDs. Direct DB edits and topology changes while serving bypass the protocol.
- Both Orders use the original Order database on a separate named volume.
  SQLite commits make attempt records immediately visible to either process.
  Each reserves its attempt ID before issuing one decrement to Catalog, using
  that ID as the Catalog operation ID. The purchase response keeps the original
  receipt format. `POST /purchase/{book_id}` accepts the same optional key,
  forwarded by Frontend. Concurrent duplicate requests elect one buyer via the
  ledger's unique constraint. Completed and recorded failed results can be
  replayed. Pending/unknown attempts never issue another decrement. Without a
  caller key, separate purchase requests represent separate purchases.
- Read `GET /attempts/{attempt_id}` directly on either Order for the status,
  timestamps, book, requested quantity and price snapshot. A crash can leave
  pending, and lost decrement acknowledgements can leave unknown even when the
  Catalog receipt proves the decrement happened. There is no distributed
  transaction between Order, Catalog and Frontend.
- For an uncertain purchase, inspect the Order attempt and the primary's
  `operations` row by the same ID. Take traffic out of service for restart or
  manual repair. Reconcile both book files and resolve pending Frontend IDs
  before restoring traffic. A committed receipt can finish callbacks by
  replaying the identical PATCH. If there is no receipt, establish the outcome
  with the writers quiesced before issuing any recovery action. Do not replay a
  purchase to repair its Order status. Frontend tracking is process-local.
  Recovery is operator-driven and neither ledger currently expires records.

## Docker integration

The overlay supplies the second Catalog, second Order, and cache-disabled
Frontend used by the live checks. Use a fresh project name for disposable
tests. From the repository root in PowerShell with a running Linux engine:

```powershell
$project = 'bazar-lab2-' + [guid]::NewGuid().ToString('N').Substring(0,8)
$composeArgs = @('-p', $project, '-f', 'compose.yaml', '-f', 'compose.lab2.yaml')
docker compose @composeArgs config --quiet
docker compose @composeArgs up --build -d
docker compose @composeArgs ps
5000..5005 | ForEach-Object { Invoke-RestMethod "http://localhost:$_/health" }
```

| Services | Container wiring | Host ports |
| --- | --- | --- |
| frontend, frontend-disabled | Both Catalog URLs and both Order URLs. One worker and four threads each, with three simultaneous outbound calls permitted to leave capacity for callbacks. Cache on/off respectively. | 5000, 5003 |
| catalog, catalog2 | Both use primary `/data/catalog.sqlite3` and mirror `/data/catalog2.sqlite3`. Each selects its own file with `CATALOG_DB_PATH`. Both callback lists contain both Frontends. | 5001, 5004 |
| order, order2 | Both use `/data/order.sqlite3`. Each calls its corresponding Catalog. | 5002, 5005 |

The base Compose topology also enables callbacks on its single Catalog.
An explicit empty callback list is reserved for the isolated historical
single-Catalog fixtures. A configured mirror requires callbacks. Requests above
the configured Frontend forwarding limit receive 503 before backend dispatch.
A stopped Catalog process can make its routed requests unavailable. Either
running Catalog can still commit to both healthy files. Both files and the
shared Order ledger depend on one storage host.

To run the existing live tests, capture the exclusive service logs and make a
temporary copy of the live configuration with the overlay's internal DNS names.
Run these commands in the same PowerShell session:

```powershell
$runDir = Join-Path ([System.IO.Path]::GetTempPath()) $project
New-Item -ItemType Directory -Path $runDir | Out-Null
$logJobs = foreach ($svc in @('frontend','frontend-disabled','order','order2')) {
    Start-Job -ArgumentList $PWD.Path,$project,$svc,$runDir -ScriptBlock {
        param($root,$projectName,$serviceName,$dir)
        Set-Location -LiteralPath $root
        docker compose -p $projectName -f compose.yaml -f compose.lab2.yaml logs --no-color --no-log-prefix -f $serviceName 2>&1 |
            ForEach-Object { [System.IO.File]::AppendAllText((Join-Path $dir "$serviceName.log"), "$_`n") }
    }
}
$config = Get-Content -Raw docs/lab2-live-config.example.json | ConvertFrom-Json
$config.modes.enabled.catalog_targets = @('http://catalog:5001','http://catalog2:5001')
$config.modes.enabled.order_targets = @('http://order:5002','http://order2:5002')
$config.modes.enabled.order_logs = @((Join-Path $runDir 'order.log'), (Join-Path $runDir 'order2.log'))
$config.modes.enabled.frontend_log = Join-Path $runDir 'frontend.log'
$config.modes.disabled.frontend_log = Join-Path $runDir 'frontend-disabled.log'
$env:BAZAR_LIVE_CONFIG = Join-Path $runDir 'live.json'
[System.IO.File]::WriteAllText($env:BAZAR_LIVE_CONFIG, ($config | ConvertTo-Json -Depth 8))
# Check that all four logs have started receiving service output.
Get-ChildItem -LiteralPath $runDir
python -m unittest tests.test_lab2_live -v
Stop-Job $logJobs
Remove-Job $logJobs
Remove-Item Env:BAZAR_LIVE_CONFIG
docker compose @composeArgs stop
```

Health reports process liveness. The live suite checks replica routing, matching
Order logs, synchronized data and Frontend invalidation. The regular discovery
suite also runs these checks on a temporary loopback HTTP pair and injects
callback and storage failures. Use the published benchmark results for their
original single-replica baseline only.
