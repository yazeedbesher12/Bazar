# Actual independent REST benchmark commands and environment

Date: 13 December 2026. Project: bazar-rest-phase5-3jmw3f08. Run scope:
independent-rest-replicated-docker. All six publications used Docker-assigned
loopback ports. Normal configuration validated five services; the actual benchmark
used six. Four backend volumes and two Frontend recovery volumes were exclusive.
The sanitized resolved and inspected runtime configuration is in evidence.zip.

## Commands actually executed

Commands were run at the repository root using .venv/Scripts/python.exe.
The private environment file was outside Git under the temporary project directory.

```powershell
docker info
docker compose version
python -m tools.lab2.rest_start --project bazar-rest-phase5-3jmw3f08 --env-file C:/Users/DVDSTORE/AppData/Local/Temp/bazar-rest-phase5-3jmw3f08/.env.rest.local --benchmark --build
python -m tools.lab2.benchmark --config C:/Users/DVDSTORE/AppData/Local/Temp/bazar-rest-phase5-3jmw3f08/live.json --output docs/lab2-results/rest-replicated-run --rounds 3 --repetitions 100 --warmup 10
python -m unittest discover -s tests -v
python -m unittest tests.test_lab2_experiments -v
python -m tools.lab2.audit_results docs/lab2-results/rest-replicated-run
python -m tools.lab2.render_design
python -m compileall -q frontend catalog order tools tests
git diff --check
```

run_phase5.py, common.py, finalize_runtime.py, write_results.py, write_audit.py
and final_validation.py in the archive capture the actual orchestration and
post-processing. Docker inspect, exec, port and logs commands collected configuration,
health, SQL records and readable logs. Full tests ran after timing, preventing
live tests from mutating stock during benchmarks. BAZAR_LIVE_CONFIG named live.json;
three BAZAR_* credential variables were populated only in child-process environments.
Internal endpoints on all six services rejected unauthenticated requests with 403.

The finalizer used the exact project, private env file, compose.rest.yaml and
compose.rest.benchmark.yaml with down --volumes --rmi local. It checked all six
volume names and ownership labels before removal. Afterwards project inventories
for containers, volumes, network and image tags were empty. All six unrelated
stopped containers remained. There was no global prune or normal database reset.

## Environment and measurement boundary

Docker client/server 29.4.0; Compose v5.1.2; Docker Desktop Linux WSL2,
12 allocated CPUs and approximately 7.577 GiB memory as captured by docker info.
Container versions: {"python": "3.12.16 (main, Nov 24 2026, 05:00:06) [GCC 14.2.0]", "sqlite": "3.46.1", "dependencies": {"Flask": "3.1.2", "requests": "2.32.5", "gunicorn": "23.0.0"}}.
Client: 3.14.3 (tags/v3.14.3:323c59a, Feb  3 2026, 16:04:56) [MSC v.1944 64 bit (AMD64)]; platform: Windows-11-10.0.26200-SP0.
Client dependencies: {"Flask": "3.1.2", "Werkzeug": "3.1.9", "requests": "2.32.5", "matplotlib": "3.11.2"}.
Each service used one Gunicorn worker and eight threads, with three Frontend
outbound slots and Order capacity two (one active, one queued coordinator).

The working tree was uncommitted on main at base 32814a8. measured-source.json
records the actual file hashes at measurement start. measured-benchmark.py matches
its recorded SHA-256 exactly. Subsequent benchmark source changes refine report
wording, plot grouping and captions only; the timed workload and request counts
were unchanged. Current application source and REST Compose files match their
Phase 5 initial hashes.

Timers wrap real HTTP request/response-body completion using perf_counter_ns;
JSON decoding, consistency requests and bounded log draining occur outside them.
The three rounds alternate disabled/enabled, enabled/disabled, disabled/enabled.
Each phase uses ten excluded warmups and 100 timed repetitions. All sixteen
groups contain 300 samples, totaling 4,800. Sample SD uses n-1; p95 uses nearest rank.
Derived protocol-pairs.csv sums existing begin/complete durations, with 300 pairs
per mode. Those 600 sums are not additional timed HTTP requests.

Twenty-four checkpoints compare full journals, versioned books, Order events and
attempts, and Frontend readiness. Each of 660 successful purchases including
warmups maps to one Catalog decrement and version increment. SQL snapshots
confirmed 1,332 done Catalog operations, 660 completed attempts and 1,980 events
at benchmark end. After live tests there were 1350 Catalog operations and
{'completed': 672} Order states, with equal replicas and no negative stock.

## Verification results and retained development evidence

The full suite passed 139 tests in 576.179 seconds, zero failures/skips,
including all five live Docker tests. Sixteen focused benchmark regressions passed.
Independent raw-data recalculation and all six final graph reproductions passed.
The final PDF has three A4 pages, rendered with PDFium and visually inspected.

An initial driver preflight expected a nonexistent state field in /ready; the
endpoint correctly returns ready. The driver stopped before timing, was corrected,
and both transcripts are retained. One newly written synthetic corruption test
initially supplied invalid cache events; its fixture was corrected and all sixteen
regressions then passed. No failed benchmark experiment was deleted: the single
actual timed run completed successfully with all 4,800 requests.

Initial combined update/read plots and their audit are retained under
initial-combined-plots in the archive. Final graphs separate update latency from
post-invalidation reads and label callback overhead as enabled mode. This was a
presentation-only refinement. Raw measurements and summary values were unchanged.

Historical shared-storage/host datasets, Lab 1 evidence and previous Docker
archives retain their original hashes. The previous report and audit were copied
before authorized replacement and are archived. Separate-machine execution and
performance remain unverified. No automatic failover or cross-service distributed
transaction is implemented. Private local configuration remains outside Git.
