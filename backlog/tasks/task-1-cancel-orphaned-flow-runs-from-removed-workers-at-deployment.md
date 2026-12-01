---
id: task-1
depends: []
flags:
  researched: true
  planned: false
  implemented: false
  reviewed: false
  done: false
---

## Description

`prefect-streamline deploy` must clear the work pools it manages before applying deployments. Three populations are cancelled:

1. **Every `PENDING` run, without condition.** A `PENDING` run whose worker dies before reporting a state stays `PENDING` forever. Each one keeps counting against the concurrency limit: the Prefect dispatch query computes `GREATEST(0, concurrency_limit - COUNT(flow_run WHERE state_type IN ('RUNNING','PENDING')))`, so once orphans outnumber the limit the worker receives zero runs and the queue stalls. No age filter: the deploy cancels every `PENDING` run of a managed pool, including a run just submitted. The deployments recreate runs for future intervals after the restart.
2. **Every `RUNNING` run, without condition.** A run still executing at deployment time holds a concurrency slot and runs code submitted by the previous agent. The deploy cancels it, so no execution started before the restart survives. The deployments recreate runs for future intervals.
3. **Every `Late` run.** A run in state type `SCHEDULED`, state name `Late`, already missed its scheduled start. Prefect records no worker on these runs, so "assigned to a removed agent" is not computable: every `Late` run of a managed pool is cancelled unconditionally.

Production incident on 2026-12-01: 21 `PENDING`/`Submitting` runs from a dead `ProcessWorker` (2026-11-26 18:16 → 2026-11-27 10:16) held all 4 slots of `pool.process`, and 231 `Late` runs piled up in the same queue for ~4 days.

Deployments are the only lifecycle event this library controls, so the three cleanups run there, restricted to the work pools declared in the deploy book.

### Benefits

- Deploying repairs a stalled pool without a manual `bulk_set_state` call.
- No stale run survives a deployment: the pool restarts from a clean state.
- No execution started by the previous agent survives the restart either.
- The restart is deterministic; no threshold to tune and no run left behind.

### Risks

- Cancelled runs are marked as not executed. Past intervals they covered are not replayed by the scheduler; only intervals scheduled from now on run. A backfill needs a manual recreation.
- Cancelling every `PENDING` run races with live workers: a run submitted seconds earlier is aborted. The worker sees a non-`PENDING` state and aborts its submission (`_propose_pending_state`), but a process already spawned may run briefly before it observes the cancellation.
- Cancelling every `RUNNING` run aborts work in progress. A partially processed batch loses its progress, and the run is not replayed. `--no-cancel-running` is the guard.
- Cancelling every `PENDING`, `RUNNING` and `Late` run of a pool is destructive by design. The `--no-clean-pending`, `--no-cancel-running` and `--no-cancel-late` flags are the guards.
- Transitioning out of `PENDING`, `RUNNING` or `SCHEDULED` through the API may require `force=True` depending on the server version.

## Implementation Plan

### Todo

- [ ] Create `src/prefect_streamline/core/flowrun.py` with a private paging helper (raw page length drives the offset, so client-side pool filtering never truncates the scan), `cancel_pending_flow_runs(client, work_pool_names: Optional[Iterable[str]] = None) -> List[UUID]`, `cancel_running_flow_runs(...) -> List[UUID]`, `cancel_late_flow_runs(...) -> List[UUID]` and `clean_flow_runs(client, work_pool_names=None, clean_pending=True, cancel_running=True, cancel_late=True) -> List[UUID]`. Each function filters on `state.type`, re-reads the run before cancelling, transitions to `Cancelled(name="Cancelled", message=...)` with `force=True`, and skips and logs a run that left the targeted state. Messages: `...PENDING run cleared at deployment`, `...running run cleared at deployment`, `...late run cleared at deployment`. `clean_flow_runs` runs PENDING first, then RUNNING, then Late, and logs `cancelled PENDING flow run {id}` / `cancelled running flow run {id}` / `cancelled late flow run {id}`. No age condition.
- [ ] Call `clean_flow_runs` from `deploy(book, timeout=60000, clean_pending=True, cancel_running=True, cancel_late=True)` after the health check and before the `deployment.apply()` loop, through `get_client(sync_client=True)`, with the pool set collected from `book.deploy_flows`; the set keeps `None` when a flow declares no pool, so the default pool is managed like the named pools. Open the client only when at least one cleanup is enabled.
- [ ] Add the unit tests in `tests/units/core/test_flowrun.py` with a recording fake client covering: PENDING, RUNNING and Late selection and forced cancellation, other-pool runs kept, other states untouched, pagination of 201 runs, race skip when the re-read shows another state, Late name filter, PENDING-before-RUNNING-before-Late order, every `clean_pending`/`cancel_running`/`cancel_late` flag combination.
- [ ] Add the integration tests in `tests/integrations/test_deploybook.py` with the fixtup `prefect` + `fake_flow` fixtures: runs forced to `PENDING`, `RUNNING` and `Late` before `deploybook.deploy()` end up `CANCELLED`; `deploybook.deploy(clean_pending=False, cancel_running=False, cancel_late=False)` leaves them untouched.
- [ ] Thread the parameters through `deploybook.deploy(clean_pending=True, cancel_running=True, cancel_late=True)` and add CLI options on `prefect-streamline deploy`: `--clean-pending/--no-clean-pending`, `--cancel-running/--no-cancel-running` and `--cancel-late/--no-cancel-late`, all defaulting on, forwarded to `deploybook.deploy()`.
- [ ] Add the acceptance test in `tests/acceptances/test_cli.py`: `deploy --help` lists the three options; a CLI `deploy` with the three opt-outs leaves a `PENDING`, a `RUNNING` and a `Late` run untouched, then a default CLI `deploy` cancels them.
- [ ] Document the three cleanups, the unconditional rule and the opt-out flags in `README.md`.

Every todo ends on its Test Plan entry passing.

### Files

- `src/prefect_streamline/core/flowrun.py` (new)
- `src/prefect_streamline/core/deploy.py`
- `src/prefect_streamline/deploybook.py`
- `src/prefect_streamline/cli.py`
- `tests/units/core/test_flowrun.py` (new)
- `tests/integrations/test_deploybook.py`
- `tests/acceptances/test_cli.py`
- `README.md`

### Test Plan

- Test category: units — `tests/units/core/test_flowrun.py`
  - Scenario: `PENDING` runs of a managed pool are cancelled with the deployment message and `force=True`; a run of another pool is kept; a `SCHEDULED` run is untouched; the scan continues past a full page of foreign-pool runs (201 runs, pool filter applied client-side)
  - Environment: recording fake client implementing `read_flow_runs`/`read_flow_run`/`set_flow_run_state`; real Prefect filter objects and `FlowRun` instances built from `prefect.client.schemas.objects`. The fake replaces the external API boundary; selection, paging and orchestration are the code under test
  - Runner: `poetry run pytest tests/units/core/test_flowrun.py`
- Test category: units — `tests/units/core/test_flowrun.py`
  - Scenario: `RUNNING` runs of a managed pool are cancelled with the running message and `force=True`; a running run of another pool is kept; a run that already left `RUNNING` when re-read is skipped
  - Environment: same recording fake client
  - Runner: `poetry run pytest tests/units/core/test_flowrun.py`
- Test category: units — `tests/units/core/test_flowrun.py`
  - Scenario: a `Late` run is cancelled whatever its age, a `Late` run of another pool is kept, a `Scheduled` non-late run is untouched; `clean_flow_runs` issues PENDING before RUNNING before Late; each flag combination skips only its family; a run whose re-read state changed is skipped
  - Environment: same recording fake client
  - Runner: `poetry run pytest tests/units/core/test_flowrun.py`
- Test category: integrations — `tests/integrations/test_deploybook.py`
  - Scenario: `PENDING`, `RUNNING` and `Late` runs created on the real server are `CANCELLED` by `deploybook.deploy()` before the deployments exist; `deploybook.deploy(clean_pending=False, cancel_running=False, cancel_late=False)` leaves the three untouched
  - Environment: fixtup `prefect` docker server on port 42000 plus `fake_flow`; real `get_client(sync_client=True)`, real filters and state transitions
  - Runner: `poetry run pytest tests/integrations/test_deploybook.py`
- Test category: acceptances — `tests/acceptances/test_cli.py`
  - Scenario: `deploy --help` lists the `--clean-pending/--no-clean-pending`, `--cancel-running/--no-cancel-running` and `--cancel-late/--no-cancel-late` options; `deploy` with the three opt-outs leaves the three probe runs untouched, then a default `deploy` cancels them
  - Environment: fixtup `prefect` docker server plus `fake_flow`, `click.testing.CliRunner` invoked from the fixture directory
  - Runner: `poetry run pytest tests/acceptances/test_cli.py -k "pending or late"`
- Behavior deliberately not tested: the Prefect dispatch SQL and `active_slots` accounting; they belong to Prefect. Tests assert the flow run state, which is what releases the slot.

## Implementation note

- `deploy()` already gates on `waiting.request_ok(f"{PREFECT_API_URL}/health")` before touching Prefect; run the three cleanups after that health check.
- `get_client()` is async by default: use `get_client(sync_client=True)` and its sync methods `read_flow_runs(flow_run_filter=..., limit=..., offset=...)`, `read_flow_run(id)`, `set_flow_run_state(id, state=..., force=True)`; filters are `FlowRunFilterStateType`, `FlowRunFilterStateName`, `FlowRunFilterState` in `prefect.client.schemas.filters`.
- `read_flow_runs` defaults to the server limit (200): page with `offset` until a short page, otherwise `PENDING`, `RUNNING` and `Late` backlogs above 200 are partially cancelled.
- `FlowRun` exposes `work_pool_name`; there is no work pool name filter in `FlowRunFilter`, so compare client-side. A flow that declares no pool runs in the default pool: the pool set keeps `None` when at least one flow declares no pool.
- A `RUNNING` run holds a concurrency slot. Forcing `Cancelled` makes its worker abort the execution; no worker id is stored on the run, hence the unconditional rule.
- A `PENDING` run carries no worker id. `infrastructure_pid` is the PID of the spawned process for a `ProcessWorker` (`ProcessWorkerResult.identifier = str(process.pid)`), never the worker id. Worker liveness cannot select runs; this is why the rule is unconditional.
- `from prefect.states import Cancelled` imports a factory function.
- CLI tests use `click.testing.CliRunner`; run them from the `fake_flow` fixture directory as the existing acceptance tests do.
- The repo runs through `poetry run alfred ci`; use `poetry run pytest` for focused runs.

## Further consideration
