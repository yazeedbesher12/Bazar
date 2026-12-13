# Final replicated run evidence

Project bazar-final-20261212 used compose.yaml, compose.lab2.yaml and the
archived ports.yaml override. All publications used assigned loopback ports.
The driver inspected environment variables and mounts, resolved all six DNS
names from every container and checked every health endpoint.

Commands executed from the repository root included docker info,
docker compose version, docker compose up --build -d with the three inputs and
the project name, docker inspect, docker port, docker exec and docker logs -f.
The benchmark command was python -m tools.lab2.benchmark --config <live.json>
--output docs/lab2-results/replicated-run --rounds 3 --repetitions 100 --warmup 10.
The full test command was python -m unittest discover -s tests -v with
BAZAR_LIVE_CONFIG set to the actual generated fixture.

Docker client/server 29.4.0 and Compose v5.1.2 ran on Docker Desktop WSL2.
Containers used Python 3.12.16, Gunicorn 23.0.0, SQLite 3.46.1, Flask 3.1.2
and requests 2.32.5. Host dependency versions are retained in metadata.json.

The initial failed capture attempt was moved into replicated-attempt-log-delay
without editing its measurements. The final run used bounded access-log
draining outside timing. The archive includes actual drivers, logs, generated
configuration and final SQL snapshots. The shared fixture contained 892 completed
Order attempts after both attempts and the final test suite, zero pending,
unknown or failed attempts, equal Catalog book rows and equal Order records.
This count includes warmups and tests. The successful benchmark accounts for
660 purchases including warmups, with 600 timed purchase samples.

All 84 tests passed in 20.623 seconds with zero failures or skips. All five
opt-in tests used this Docker fixture. Compilation, benchmark metadata/count
validation, git diff --check, historical evidence preservation and local links
in the submission documents passed. The final PDF has three A4 pages and all
three rendered pages were visually inspected.

The disposable project was removed with docker compose down --volumes --rmi
local using the exact project name and inputs. Follow-up container, volume,
network and project-image inventories returned no matches. Existing unrelated
Docker resources were preserved. The host evidence directory is
C:/Users/DVDSTORE/AppData/Local/Temp/bazar-final-20261212.

Automatic approval review rejected recursive removal of the temporary host
directory, reporting blocked by policy. The directory remains. The rejected
cleanup command was Remove-Item -LiteralPath
'C:/Users/DVDSTORE/AppData/Local/Temp/bazar-final-20261212' -Recurse -Force.
