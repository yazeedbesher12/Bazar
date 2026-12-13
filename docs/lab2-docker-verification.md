# Lab 2 Docker verification, 2026-12-12

**82 tests passed in 17.366 seconds, with zero failures or skips.** All five
opt-in tests exercised the Docker deployment. Separate fault probes covered
rollback, response loss, divergence, process outages and restarts. The replicated
fixture is ready for a controlled benchmark run. Performance was outside this
verification run.

The source was the uncommitted backend working tree on `main` at `32814a8`.
The [evidence archive](lab2-docker-evidence.zip) contains the full suite output,
all six timestamped container logs, final SQL records, resolved Compose and live
configuration, actual probe scripts, and build, probe and teardown transcripts.
Its SHA-256 is `9f008e004275d1236308534195317faedbd4b549945c7b4a683916c8e45fd712`.
The archived addresses and project name identify this completed run only.

## Environment and isolation

Docker Desktop on Windows used context `desktop-linux`, client and server
29.4.0, Compose v5.1.2, and a Linux x86_64 WSL2 engine with kernel
6.6.87.2-microsoft-standard-WSL2. The host runner used Python 3.14.3. The built
Catalog image reported Python 3.12.16, SQLite 3.46.1, Gunicorn 23.0.0, Flask
3.1.2, and requests 2.32.5. Gunicorn used one worker with four threads.

The project was `bazar-verify-1797105574356`. A temporary Compose override
replaced each port publication with a Docker-assigned loopback port. All six
containers were running and returned HTTP 200 at their published health
endpoints. From each container, each of the six service DNS names resolved and
returned HTTP 200. The runner bounded health polling to 40 attempts with a
one-second request timeout and a 0.4-second delay.

| Service | Initial host port | Observed configuration |
|---|---:|---|
| frontend | 52166 | Normal traffic, cache enabled, both Catalog URLs and both Order URLs |
| frontend-disabled | 52171 | Required second cache mode for the fixture, same backend lists |
| catalog | 52169 | Reads /data/catalog.sqlite3 |
| catalog2 | 52167 | Reads /data/catalog2.sqlite3 |
| order | 52168 | Calls catalog:5001 and uses /data/order.sqlite3 |
| order2 | 52170 | Calls catalog2:5001 and uses /data/order.sqlite3 |

Container inspection confirmed both Catalogs mounted the project's
`catalog_data` volume at `/data`, opened the same ordered pair of files for
writes, and called both Frontends. Both Orders mounted the separate
`order_data` volume at `/data`. Frontends had no data mounts. Both had a
forwarding limit of three, leaving a Gunicorn thread for callbacks.

## Routing, purchases and persistent records

- Both Catalog endpoints returned identical records for all seven book IDs. Six
  uncached Frontend searches alternated between the two Catalogs. Four
  sequential Frontend purchases alternated between Order replicas, and each
  returned attempt ID appeared in the selected Order's own log.
- The live update check warmed the cache and changed book 1 from 64 copies at
  12.50 to 67 at 17.25. Both Catalog endpoints and the next Frontend lookup
  matched. The concurrent live test completed eight purchases alongside 32
  lookups, starting at 64 and ending at 56. Its assertions checked successful
  reads against already acknowledged purchases and accepted consistency-blocked
  503s during updates.
- Two simultaneous PATCH requests to different Catalogs used the same operation
  ID, `b8917c88a9b3439aae396fd76e36814b`. Both returned the same result.
  Each SQLite file changed from 10 copies at 10.00 to 8 at 19.75, with exactly
  one primary operation row. Both cache modes returned 8. Frontend logs showed
  two pending acknowledgements with pending_updates=1, then two synchronized
  acknowledgements with pending_updates=0.
- Eight Frontend purchases with two concurrent buyers competed for three copies
  of book 3. Three returned 201 and five returned 409. Both files contained
  zero stock. The shared ledger contained three completed and five failed
  attempts. Both Order endpoints returned identical records for all eight IDs.
  Replaying each completed purchase preserved its receipt and both zero counts.

## Fault and recovery observations

| Injected condition | Observed outcome |
|---|---|
| Mirror rejected an update after the primary update statement | A temporary SQLite trigger aborted book 4's write. HTTP 503, zero operation rows, and both files still at 10 copies and 10.00. Both Frontends blocked. After removing the trigger, the same ID committed once, leaving both files at 9 copies and 9.00. |
| Catalog files disagreed | Both Frontends first acknowledged begin for book 5. The probe then changed only the disposable mirror to 8 copies while the primary held 10. Catalog returned 503, wrote no receipt, and both Frontends stayed blocked. The probe restored and verified agreement before completing the same operation. |
| Begin acknowledged but its HTTP response was lost | A temporary reverse proxy inside catalog2 forwarded to the real enabled Frontend and dropped both responses. Its trace recorded two upstream 200s for the same ID. Catalog returned 503, the enabled Frontend blocked, both books stayed at 10 copies and 10.00, and the receipt count was zero. |
| Completion acknowledged but its HTTP response was lost | Both files committed book 7 at 9 copies and 14.00. The proxy recorded two upstream 200 completions for attempt `aabc05068e2c47a39a6543e212879812`. The enabled Frontend returned fresh stock. The disabled Frontend still blocked. Order returned 503 and durably recorded unknown. Replaying the purchase on the other Order issued no second decrement. After transport recovery, replaying the committed Catalog operation released the remaining block. Both Frontends then returned 9, with one receipt and one unknown attempt. |
| One Catalog process stopped | Four Frontend searches returned 200, 503, 200, 503 as routing alternated. The surviving process remained reachable. |
| Frontend restarted with a pending begin | On an unchanged book with equal files, the restarted process returned a successful lookup and 404 for the old completion. The other Frontend retained its 503 block. The probe replayed begin, verified blocking, and completed a safe rollback after confirming the files agreed. A restarted Frontend requires operator reconciliation before normal traffic resumes. |
| Both Catalog and both Order processes restarted | Before/after SQL snapshots matched across every column of seven books per file, 32 Catalog operation records and 21 Order attempts. The unknown attempt persisted. |

The first supplemental readiness check after the Frontend restart timed out on
its former port, 52166. Docker Desktop reassigned it to 58224. The probe resumed
using the actual port and the original pending ID, then rediscovered ports after
subsequent restarts. The archive retains the failed probe and the successful
continuation. This fixture issue required no application or Compose source
change.

## Commands and cleanup

The commands below identify the actual project, compose inputs and verification
steps. The archived Python drivers contain the HTTP requests, SQL statements,
assertions, timeout values and subprocess arguments. The suite runner set
`BAZAR_LIVE_CONFIG` in its child process environment and streamed each
container's stdout and stderr to a separate readable log.

```powershell
$project = 'bazar-verify-1797105574356'
$dir = Join-Path $env:TEMP $project
$c = @('-p',$project,'-f','compose.yaml','-f','compose.lab2.yaml','-f',"$dir/ports.yaml")

docker info
docker context show
docker compose version
docker compose @c config --format json
docker compose @c up --build -d
docker compose @c ps
# verify.py used docker inspect, docker port, docker exec and docker logs -f.
# Its child command, with BAZAR_LIVE_CONFIG set to the generated live.json:
.\.venv\Scripts\python -m unittest discover -s tests -v
# faults.py and resume.py exercised the following scoped lifecycle actions:
docker compose @c restart frontend
docker compose @c stop catalog2
docker compose @c start catalog2
docker compose @c restart catalog catalog2 order order2
# After collecting SQL records and timestamped logs:
docker compose @c down --volumes --rmi local
```

Teardown removed six project containers, six project image tags, two test
volumes and one project network. Follow-up inventories showed zero remaining
project containers (including stopped), volumes, networks or tagged images.
All six pre-existing unrelated containers remained present.

## Scope for final evaluation

Use a fresh exclusive disposable project for timing, with live log capture and
both cache modes receiving callbacks. Refresh the generated URLs if ephemeral
ports change. This verification establishes functional behavior for a **single
host with local SQLite filesystem locking**. Both Catalog files share one
storage failure domain. Frontend pending state lives in memory. A stock commit
and an Order receipt can have different observed outcomes after response loss.
Recovery requires inspection of durable records and coordinated Frontend
readmission. Multi-host operation, host power-loss recovery, and replicated
performance remain unmeasured.
