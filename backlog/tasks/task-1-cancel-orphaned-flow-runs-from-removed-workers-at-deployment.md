---
id: task-1
depends: []
flags:
  researched: false
  planned: false
  implemented: false
  reviewed: false
  done: false
---

## Description

`prefect-streamline deploy` leaves flow runs stuck in `PENDING` when the worker that received them dies before reporting a state. Each stuck run keeps counting against the work pool concurrency limit: the Prefect dispatch query computes `GREATEST(0, concurrency_limit - COUNT(flow_run WHERE state_type IN ('RUNNING','PENDING')))`, so once orphans outnumber the limit the worker receives zero runs and the queue stalls indefinitely. Foreman only resets workers, pools and queues to `OFFLINE`; it never cancels orphaned flow runs.

Production incident on 2026-12-01: 21 `PENDING`/`Submitting` runs from a dead `ProcessWorker` (2026-11-26 18:16 → 2026-11-27 10:16) held all 4 slots of `pool.process`, so 231 `Late` runs never dispatched for ~4 days.

The deploy command must cancel orphaned `PENDING` runs before applying deployments. Detection rule: a run whose state timestamp is older than a configurable grace period. `PENDING` is a transient state normally left within seconds; age is the only signal that does not depend on the Prefect version or on a worker id being recorded on the run.

### Benefits

- Deploying repairs a stalled pool without a manual `bulk_set_state` call.
- Concurrency slots are released, so queued `Late` and `Scheduled` runs drain again.
- Cancellations are bounded by age, logged, and can be disabled.

### Risks

- A legitimately slow `PENDING` → `RUNNING` transition older than the grace period is cancelled. Mitigation: conservative default (1800 s), a log line per cancelled run id, and `--no-clean-orphans` to opt out.
- Cancelled runs are marked as not executed: any backfill interval they covered is lost unless recreated from the deployments.
- Transitioning out of `PENDING` through the API may require `force=True` depending on the server version.

## Implementation Plan

### Todo

- [ ] Add `cancel_orphaned_flow_runs(client, max_age: timedelta, work_pool_names: Optional[Iterable[str]] = None) -> list[UUID]` in `src/prefect_streamline/core/flowrun.py`: read flow runs in state `PENDING` with `client.read_flow_runs`, keep those whose `state.timestamp` is older than `max_age`, transition each to `Cancelled(name="Cancelled", message="Cancelled by prefect-streamline: orphaned PENDING run")` with `force=True`, skip and log a run that already left `PENDING` (race), and return the cancelled ids.

`pytest tests/units/core/test_flowrun.py` passes for: no run, fresh `PENDING` run kept, stale `PENDING` run cancelled, non-`PENDING` run untouched.

- [ ] Call the cleanup from `deploy()` in `src/prefect_streamline/core/deploy.py` right after the health check and before the `deployment.apply()` loop, with parameters `clean_orphans: bool = True` and `orphan_max_age: timedelta = timedelta(seconds=1800)`, restricting to the work pool names declared in the book when any is set; log `cancelled orphan PENDING flow run {id} (pending since {timestamp})`.

`pytest tests/units/core/test_deploy.py` passes with a test asserting the cancellation runs before the first `apply()` and is skipped when `clean_orphans=False`.

- [ ] Thread the parameters through `deploybook.deploy()` and add CLI options on `prefect-streamline deploy`: `--clean-orphans/--no-clean-orphans` (default on) and `--orphan-max-age SECONDS` (default `1800`).

`prefect-streamline deploy --help` lists both options; `pytest tests/acceptances/test_cli.py -k orphan` passes.

- [ ] Document the cleanup, its default grace period and the opt-out flag in `README.md`.

`rg "orphan" README.md` returns the new section.

### Files

- `src/prefect_streamline/core/flowrun.py` (new)
- `src/prefect_streamline/core/deploy.py`
- `src/prefect_streamline/deploybook.py`
- `src/prefect_streamline/cli.py`
- `tests/units/core/test_flowrun.py` (new)
- `tests/units/core/test_deploy.py`
- `tests/acceptances/test_cli.py`
- `README.md`

### Test Plan

- Test category: unit — `tests/units/core/test_flowrun.py`
  - Scenario: stale `PENDING` run cancelled with `force=True`, recent `PENDING` run kept, `SCHEDULED`/`RUNNING` runs untouched, empty result on a clean pool
  - Environment: Prefect ephemeral API server from `prefect.testing.fixtures`; real `PrefectClient`, runs created and forced into `PENDING` through the client — no mock of the Prefect client
  - Runner: `poetry run pytest tests/units/core/test_flowrun.py`
- Test category: unit — `tests/units/core/test_deploy.py`
  - Scenario: `deploy()` cancels orphans before the first `deployment.apply()`, and does nothing when `clean_orphans=False`
  - Environment: fake Prefect client recording calls, injected into `deploy()`; real `DeployBook`
  - Runner: `poetry run pytest tests/units/core/test_deploy.py`
- Test category: acceptance — `tests/acceptances/test_cli.py`
  - Scenario: a stale `PENDING` run is `CANCELLED` after `prefect-streamline deploy --orphan-max-age 1`, and `--no-clean-orphans` leaves it `PENDING`
  - Environment: fixtup `prefect` fixture (docker Prefect server, `PREFECT_API_URL=http://localhost:42000/api`) and the `fake_flow` fixture
  - Runner: `poetry run pytest tests/acceptances/test_cli.py -k orphan`
- Behavior deliberately not tested: the Prefect server dispatch SQL and `active_slots` accounting; they belong to Prefect. Tests assert the flow run state, which is what releases the slot.

## Implementation note

- `deploy()` already gates on `waiting.request_ok(f"{PREFECT_API_URL}/health")` before touching Prefect; run the cleanup after that health check.
- Prefect client entry points: `prefect.client.orchestration.get_client()` (sync context manager), `client.read_flow_runs(flow_run_filter=..., limit=...)`, `client.set_flow_run_state(flow_run_id, state=..., force=True)`; `FlowRunFilterState`/`FlowRunFilterStateType` are in `prefect.client.schemas.filters`.
- `FlowRun.state.timestamp` is refreshed on each transition; use it, not `expected_start_time`, for the age rule.
- CLI tests use `click.testing.CliRunner`; run them from the `fake_flow` fixture directory as the existing acceptance tests do.
- The repo runs through `poetry run alfred ci`; use `poetry run pytest` for focused runs.

## Further consideration

- A standalone `prefect-streamline clean-orphans` command would clean a pool without redeploying, which is what an on-call operator needs during an incident.
- Raising pool concurrency during a backlog recovery is an operational choice, not a library concern.
