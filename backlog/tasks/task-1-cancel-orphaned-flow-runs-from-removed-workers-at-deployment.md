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

`prefect-streamline deploy` leaves flow runs stuck in active states that keep consuming the work pool. Two populations must be cancelled at deploy time:

1. **Orphaned `PENDING` runs.** A `PENDING` run whose worker dies before reporting a state stays `PENDING` forever. Each one keeps counting against the concurrency limit: the Prefect dispatch query computes `GREATEST(0, concurrency_limit - COUNT(flow_run WHERE state_type IN ('RUNNING','PENDING')))`, so once orphans outnumber the limit the worker receives zero runs and the queue stalls. Foreman only resets workers, pools and queues to `OFFLINE`; it never cancels orphaned flow runs. Rule: `PENDING` older than a configurable grace period (default 1800 s), because a healthy `PENDING` → `RUNNING` transition lasts seconds.
2. **`Late` runs.** A run in state type `SCHEDULED`, state name `Late`, already missed its scheduled start. Prefect records no worker on these runs, so "assigned to a removed agent" is not computable: every `Late` run of a work pool the deploy book manages is cancelled unconditionally, with no age threshold.

Production incident on 2026-12-01: 21 `PENDING`/`Submitting` runs from a dead `ProcessWorker` (2026-11-26 18:16 → 2026-11-27 10:16) held all 4 slots of `pool.process`, and 231 `Late` runs piled up in the same queue for ~4 days.

Deployments are the only lifecycle event this library controls, so both cleanups run there, restricted to the work pools declared in the deploy book.

### Benefits

- Deploying repairs a stalled pool without a manual `bulk_set_state` call.
- Concurrency slots are released and the `Late` backlog is dropped, so the queue restarts from the deployments rather than replaying days of missed intervals.
- The `PENDING` cleanup is bounded by age, logged, and can be disabled; the `Late` cleanup is explicit and has its own switch.

### Risks

- Cancelled runs are marked as not executed. A `Late` run covering a past interval is lost; only intervals the deployments schedule from now on are executed. Recreating the backlog needs a manual backfill.
- Cancelling every `Late` run of a pool is destructive by design: it also drops runs an operator may still want. The `--no-cancel-late` flag is the guard.
- A legitimately slow `PENDING` → `RUNNING` transition older than the grace period is cancelled. Mitigation: conservative default, a log line per cancelled run id, and `--no-clean-orphans`.
- Transitioning out of `PENDING` or `SCHEDULED` through the API may require `force=True` depending on the server version.

## Implementation Plan

### Todo

- [ ] Add `cancel_orphaned_flow_runs(client, max_age: timedelta, work_pool_names: Optional[Iterable[str]] = None) -> list[UUID]` in `src/prefect_streamline/core/flowrun.py`: read flow runs in state `PENDING` with `client.read_flow_runs`, keep those whose `state.timestamp` is older than `max_age`, transition each to `Cancelled(name="Cancelled", message="Cancelled by prefect-streamline: orphaned PENDING run")` with `force=True`, skip and log a run that already left `PENDING` (race), and return the cancelled ids.

`pytest tests/units/core/test_flowrun.py` passes for: no run, fresh `PENDING` run kept, stale `PENDING` run cancelled, non-`PENDING` run untouched.

- [ ] Add `cancel_late_flow_runs(client, work_pool_names: Optional[Iterable[str]] = None) -> list[UUID]` in the same module: read flow runs with `state.type.any_=[StateType.SCHEDULED]` and `state.name.any_=["Late"]`, keep those whose `work_pool_name` belongs to the book (all pools when the book names none), transition each to `Cancelled(name="Cancelled", message="Cancelled by prefect-streamline: late run")` with `force=True`, with no age condition, and return the cancelled ids.

`pytest tests/units/core/test_flowrun.py` passes for: `Late` run in a managed pool cancelled, `Late` run in another pool kept, `SCHEDULED` run that is not late kept, empty result when nothing is late.

- [ ] Call both cleanups from `deploy()` in `src/prefect_streamline/core/deploy.py` after the health check and before the `deployment.apply()` loop, with parameters `clean_orphans: bool = True`, `orphan_max_age: timedelta = timedelta(seconds=1800)`, and `cancel_late: bool = True`; log `cancelled late flow run {id}`, then `cancelled orphan PENDING flow run {id} (pending since {timestamp})`.

`pytest tests/units/core/test_deploy.py` passes with a test asserting both cancellations run before the first `apply()`, and each is skipped by its flag.

- [ ] Thread the parameters through `deploybook.deploy()` and add CLI options on `prefect-streamline deploy`: `--clean-orphans/--no-clean-orphans` (default on), `--orphan-max-age SECONDS` (default `1800`) and `--cancel-late/--no-cancel-late` (default on).

`prefect-streamline deploy --help` lists the three options; `pytest tests/acceptances/test_cli.py -k "orphan or late"` passes.

- [ ] Document both cleanups, the default grace period, the unconditional late cancellation and the opt-out flags in `README.md`.

`rg "orphan|late" README.md` returns the new section.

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
- Test category: unit — `tests/units/core/test_flowrun.py`
  - Scenario: `Late` run of a managed pool cancelled regardless of age, `Late` run of another pool kept, freshly `Scheduled` run kept
  - Environment: same ephemeral API server; runs created and forced into state `Late` through the client
  - Runner: `poetry run pytest tests/units/core/test_flowrun.py`
- Test category: unit — `tests/units/core/test_deploy.py`
  - Scenario: `deploy()` cancels `PENDING` orphans then `Late` runs before the first `deployment.apply()`; each cleanup is skipped by its flag
  - Environment: fake Prefect client recording calls, injected into `deploy()`; real `DeployBook`
  - Runner: `poetry run pytest tests/units/core/test_deploy.py`
- Test category: acceptance — `tests/acceptances/test_cli.py`
  - Scenario: a stale `PENDING` run and a `Late` run are `CANCELLED` after `prefect-streamline deploy --orphan-max-age 1`, while `--no-cancel-late` leaves the `Late` run untouched
  - Environment: fixtup `prefect` fixture (docker Prefect server, `PREFECT_API_URL=http://localhost:42000/api`) and the `fake_flow` fixture
  - Runner: `poetry run pytest tests/acceptances/test_cli.py -k "orphan or late"`
- Behavior deliberately not tested: the Prefect server dispatch SQL and `active_slots` accounting; they belong to Prefect. Tests assert the flow run state, which is what releases the slot.

## Implementation note

- `deploy()` already gates on `waiting.request_ok(f"{PREFECT_API_URL}/health")` before touching Prefect; run both cleanups after that health check.
- Prefect client entry points: `prefect.client.orchestration.get_client()` (sync context manager), `client.read_flow_runs(flow_run_filter=..., limit=..., offset=...)`, `client.set_flow_run_state(flow_run_id, state=..., force=True)`; filters are `FlowRunFilterStateType`, `FlowRunFilterStateName`, `FlowRunFilterState` in `prefect.client.schemas.filters`.
- `read_flow_runs` defaults to the server limit (200): page with `offset` until a short page, otherwise `Late` backlogs above 200 are partially cancelled.
- `FlowRun.state.timestamp` is refreshed on each transition; use it, not `expected_start_time`, for the age rule.
- `FlowRun` exposes `work_pool_name`; there is no work pool name filter in `FlowRunFilter`, so compare client-side. A book that declares no pool manages the default pool (`work_pool_name is None`).
- CLI tests use `click.testing.CliRunner`; run them from the `fake_flow` fixture directory as the existing acceptance tests do.
- The repo runs through `poetry run alfred ci`; use `poetry run pytest` for focused runs.

## Further consideration

- Standalone `prefect-streamline clean-orphans` and `clean-late` commands would clean a pool without redeploying, which is what an on-call operator needs during an incident.
- Raising pool concurrency during a backlog recovery is an operational choice, not a library concern.
