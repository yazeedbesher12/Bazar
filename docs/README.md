# Submission documentation

The submission documents are:

- [Design report](design-report.md): architecture, implementation, concurrency,
  evaluation, trade-offs, limitations, and running instructions.
- [PDF report](design-report.pdf): A4 edition for submission.
- [Verification record](verification.md): actual Step 4 host and Docker checks,
  results, and historical environment blockers.
- [Sample output](sample-output.txt): captured CLI and verification output.

The [root README](../README.md) contains complete setup, API, CLI, and test
instructions. The report summarizes the verified implementation; the evidence
files retain the original measurements and distinguish host mocks from real
Docker execution.

## Lab 2

- [Three-page design report](lab2-design.pdf) and [editable source](lab2-design.md).
- [Installation, integration tests, and benchmark commands](lab2-execution.md).
- [Frontend invalidation API contract for Catalog integration](cache-invalidation-api.md).
- [Experimental results, charts, and integration blockers](lab2-results.md).
- [Raw measurements and generated tables](lab2-results/host-baseline/results.md).
- [Actual CLI/protocol output](lab2-results/host-baseline/sample-program-output.txt).
- [Final test transcript and Docker readiness evidence](lab2-verification.txt).

Lab 2 results currently cover single-replica host HTTP only. Backend replication,
automatic invalidation callbacks, and updated Compose are not present in the
verified source; replicated experiments remain pending and are clearly marked.
