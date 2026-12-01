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

`prefect-streamline deploy` must clear the work pools it manages before applying deployments. Two populations are cancelled:

1. **Every `PENDING` run, without condition.** A `PENDING` run whose worker dies before reporting a state stays `PENDING` forever. Each one keeps counting against the concurrency limit: the Prefect dispatch query computes `GREATEST(0, concurrency_limit - COUNT(flow_run WHERE state_type IN ('RUNNING','PENDING')))`, so once orphans outnumber the limit the worker receives zero runs and the queue stalls. No age filter: the deploy cancels every `PENDING` run of a managed pool, including a run just submitted. The deployments recreate runs for future intervals after the restart.
2. **Every `Late` run.** A run in state type `SCHEDULED`, state name `Late`, already missed its scheduled start. Prefect records no worker on these runs, so "assigned to a removed agent" is not computable: every `Late` run of a managed pool is cancelled unconditionally.

Production incident on 2026-12-01: 21 `PENDING`/`Submitting` runs from a dead `ProcessWorker` (2026-11-26 18:16 → 2026-11-27 10:16) held all 4 slots of `pool.process`, and 231 `Late` runs piled up in the same queue for ~4 days.

Deployments are the only lifecycle event this library controls, so both cleanups run there, restricted to the work pools declared in the deploy book.

### Benefits

- Deploying repairs a stalled pool without a manual `bulk_set_state` call.
- No stale run survives a deployment: the pool restarts from a clean state.
- The restart is deterministic; no threshold to tune and no run left behind.

### Risks

- Cancelled runs are marked as not executed. Past intervals they covered are not replayed by the scheduler; only intervals scheduled from now on run. A backfill needs a manual recreation.
- Cancelling every `PENDING` run races with live workers: a run submitted seconds earlier is aborted. The worker sees a non-`PENDING` state and aborts its submission (`_propose_pending_state`), but a process already spawned may run briefly before it observes the cancellation.
- Cancelling every `Late` and `PENDING` run of a pool is destructive by design. The `--no-clean-pending` and `--no-cancel-late` flags are the guards.
- Transitioning out of `PENDING` or `SCHEDULED` through the API may require `force=True` depending on the server version.

## Implementation Plan

### Todo

- [ ] Add `cancel_pending_flow_runs(client, work_pool_names: Optional[Iterable[str]] = None) -> list[UUID]` in `src/prefect_streamline/core/flowrun.py`: page through `client.read_flow_runs` with `state.type.any_=[StateType.PENDING]`, keep the runs whose `work_pool_name` belongs to the book (all pools when the book names none), transition each to `Cancelled(name="Cancelled", message="Cancelled by prefect-streamline: PENDING run cleared at deployment")` with `force=True`, skip and log a run that already left `PENDING` (race), and return the cancelled ids. No age condition.

`pytest tests/units/core/test_flowrun.py` passes for: fresh `PENDING` run cancelled, run in another pool kept, non-`PENDING` run untouched, empty result on a clean pool.

- [ ] Add `cancel_late_flow_runs(client, work_pool_names: Optional[Iterable[str]] = None) -> list[UUID]` in the same module: read flow runs with `state.type.any_=[StateType.SCHEDULED]` and `state.name.any_=["Late"]`, keep those whose `work_pool_name` belongs to the book, transition each to `Cancelled(name="Cancelled", message="Cancelled by prefect-streamline: late run cleared at deployment")` with `force=True`, and return the cancelled ids.

`pytest tests/units/core/test_flowrun.py` passes for: `Late` run in a managed pool cancelled, `Late` run in another pool kept, `SCHEDULED` run that is not late kept, empty result when nothing is late.

- [ ] Call both cleanups from `deploy()` in `src/prefect_streamline/core/deploy.py` after the health check and before the `deployment.apply()` loop, with parameters `clean_pending: bool = True` and `cancel_late: bool = True`; log `cancelled PENDING flow run {id}` and `cancelled late flow run {id}`.

`pytest tests/units/core/test_deploy.py` passes with a test asserting both cancellations run before the first `apply()`, and each is skipped by its flag.

- [ ] Thread the parameters through `deploybook.deploy()` and add CLI options on `prefect-streamline deploy`: `--clean-pending/--no-clean-pending` (default on) and `--cancel-late/--no-cancel-late` (default on).

`prefect-streamline deploy --help` lists the two options; `pytest tests/acceptances/test_cli.py -k "pending or late"` passes.

- [ ] Document both cleanups, the unconditional cancellation and the opt-out flags in `README.md`.

`rg "PENDING|late" README.md` returns the new section.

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
  - Scenario: every `PENDING` run of a managed pool is cancelled with `force=True`, including one created seconds earlier; `SCHEDULED`/`RUNNING` runs untouched; empty result on a clean pool
  - Environment: Prefect ephemeral API server from `prefect.testing.fixtures`; real `PrefectClient`, runs created and forced into `PENDING` through the client — no mock of the Prefect client
  - Runner: `poetry run pytest tests/units/core/test_flowrun.py`
- Test category: unit — `tests/units/core/test_flowrun.py`
  - Scenario: `Late` run of a managed pool cancelled regardless of age, `Late` run of another pool kept, freshly `Scheduled` run kept
  - Environment: same ephemeral API server; runs created and forced into state `Late` through the client
  - Runner: `poetry run pytest tests/units/core/test_flowrun.py`
- Test category: unit — `tests/units/core/test_deploy.py`
  - Scenario: `deploy()` cancels `PENDING` runs then `Late` runs before the first `deployment.apply()`; each cleanup is skipped by its flag
  - Environment: fake Prefect client recording calls, injected into `deploy()`; real `DeployBook`
  - Runner: `poetry run pytest tests/units/core/test_deploy.py`
- Test category: acceptance — `tests/acceptances/test_cli.py`
  - Scenario: a `PENDING` run and a `Late` run are `CANCELLED` after `prefect-streamline deploy`; `--no-clean-pending` leaves the `PENDING` run untouched and `--no-cancel-late` leaves the `Late` run untouched
  - Environment: fixtup `prefect` fixture (docker Prefect server, `PREFECT_API_URL=http://localhost:42000/api`) and the `fake_flow` fixture
  - Runner: `poetry run pytest tests/acceptances/test_cli.py -k "pending or late"`
- Behavior deliberately not tested: the Prefect server dispatch SQL and `active_slots` accounting; they belong to Prefect. Tests assert the flow run state, which is what releases the slot.

## Implementation note

- `deploy()` already gates on `waiting.request_ok(f"{PREFECT_API_URL}/health")` before touching Prefect; run both cleanups after that health check.
- Prefect client entry points: `prefect.client.orchestration.get_client()` (sync context manager), `client.read_flow_runs(flow_run_filter=..., limit=..., offset=...)`, `client.set_flow_run_state(flow_run_id, state=..., force=True)`; filters are `FlowRunFilterStateType`, `FlowRunFilterStateName`, `FlowRunFilterState` in `prefect.client.schemas.filters`.
- `read_flow_runs` defaults to the server limit (200): page with `offset` until a short page, otherwise `PENDING` and `Late` backlogs above 200 are partially cancelled.
- `FlowRun` exposes `work_pool_name`; there is no work pool name filter in `FlowRunFilter`, so compare client-side. A book that declares no pool manages the default pool (`work_pool_name is None`).
- A `PENDING` run carries no worker id. `infrastructure_pid` is the PID of the spawned process for a `ProcessWorker` (`ProcessWorkerResult.identifier = str(process.pid)`), never the worker id. Worker liveness cannot select runs; this is why the rule is unconditional.
- CLI tests use `click.testing.CliRunner`; run them from the `fake_flow` fixture directory as the existing acceptance tests do.
- The repo runs through `poetry run alfred ci`; use `poetry run pytest` for focused runs.

## Further consideration

- Standalone `prefect-streamline clean-pending` and `clean-late` commands would clean a pool without redeploying, which is what an on-call operator needs during an incident.
- A dry-run mode that lists the runs to cancel before the destructive pass would make the unconditional rule safer to operate.
