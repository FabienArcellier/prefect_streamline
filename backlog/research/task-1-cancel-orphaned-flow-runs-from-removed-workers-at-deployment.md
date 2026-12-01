---
task_id: task-1
task_title: Cancel orphaned flow runs from removed workers at deployment
date: 2026-12-01
status: draft
---

# Research Report: Cancel orphaned flow runs from removed workers at deployment

## Context

`prefect-streamline deploy` must clear the work pools it manages before applying deployments: cancel every `PENDING` run and every `Late` run of those pools, so stale runs stop consuming concurrency slots and the queue restarts. The task is scoped to the deploy command; no standalone command is in scope. This research identifies the Prefect client contracts, the deploy entry points, and the project's test conventions.

---

## Codebase Analysis

### Dominant Architectural Patterns

- **Thin CLI over core functions**: `src/prefect_streamline/cli.py` converts options and calls `prefect_streamline.deploybook`, which delegates to `prefect_streamline.core.deploy`. No business logic in the CLI layer.
- **Module-level deploy book**: `deploybook.py` keeps a global `_deploy_book`, with `use_dedicated_deploybook()` as a context manager for isolated tests. `core/deploy.py` holds the `DeployBook`/`DeployFlow` dataclasses and the `deploy()` function.
- **Dataclasses for configuration**: `DeployFlow` is a `@dataclasses.dataclass` with `__post_init__` defaults and a `format()` method; no pydantic on the library side.
- **Prefect SDK usage**: `deploy()` calls `flow.to_deployment(...).apply()`, and checks API health through `core/waiting.request_ok(f"{PREFECT_API_URL}/health")`.

### Naming Conventions and Code Style

- Files: lowercase, no prefix (`deploy.py`, `waiting.py`, `importutils.py`).
- Functions: `verb_noun` (`create_deploy_book`, `register`, `deploy`, `request_ok`).
- Constants: module-level uppercase (`PAGE_SIZE` follows this if added).
- Imports: stdlib, third-party (`prefect`), then local (`from prefect_streamline.core import waiting`).
- Type hints everywhere; `Optional[...]`, `List[...]` kept for Python 3.10 compatibility.
- Docstrings: module docstring with a doctest-style outline; function docstrings only where behavior is not obvious.

### Key Integration Points

| Integration Point | Location | Type | Notes |
|-------------------|----------|------|-------|
| Deploy entry point | `src/prefect_streamline/core/deploy.py::deploy` | Python API | sync; health check then `deployment.apply()` loop |
| CLI deploy command | `src/prefect_streamline/cli.py::deploy_cmd` | click | options `--discover`, `--list`, `--module`, argument `path` |
| Deploy book facade | `src/prefect_streamline/deploybook.py::deploy` | Python API | passes nothing today; call site for new parameters |
| Prefect sync client | `prefect.client.orchestration.get_client(sync_client=True)` | REST | context manager; `read_flow_runs`, `read_flow_run`, `set_flow_run_state` |
| Prefect states | `prefect.states.Cancelled` | helper | factory function, not a class |
| Prefect filters | `prefect.client.schemas.filters` | pydantic | `FlowRunFilter`, `FlowRunFilterState`, `FlowRunFilterStateType`, `FlowRunFilterStateName` |
| State types | `prefect.client.schemas.objects.StateType` | enum | `PENDING`, `SCHEDULED` |
| Test Prefect server | `tests/fixture/prefect/` | fixtup docker | `fixtup.up('prefect')`, `PREFECT_API_URL=http://localhost:42000/api` |

### Anti-patterns and Known Pitfalls

- **Default `get_client()` is async.** `get_client()` returns `PrefectClient` (async). The sync variant requires `get_client(sync_client=True)`; omitting the flag yields coroutines that are never awaited.
- **`read_flow_runs` is capped.** The server default limit is 200. A `Late` backlog larger than 200 needs explicit `limit`/`offset` paging, otherwise the cleanup is partial (production backlog was 231).
- **No work pool filter on flow runs.** `FlowRunFilter` has no work-pool criterion. `FlowRun.work_pool_name` must be compared client-side.
- **No worker id on a flow run.** `FlowRun` has no `worker_id`; `infrastructure_pid` is the spawned process PID for a `ProcessWorker` (`ProcessWorkerResult.identifier = str(process.pid)`, then `update_flow_run(infrastructure_pid=...)`). Worker liveness cannot select runs, hence the unconditional rules.
- **`force=True` bypasses orchestration.** `set_flow_run_state(..., force=True)` accepts `PENDING`/`SCHEDULED` → `CANCELLED` regardless of policy. The state read before the transition is the only guard; re-read each run before cancelling to skip a run that already became `RUNNING`.
- **State factory, not class.** `from prefect.states import Cancelled` imports a function; `Cancelled(name=..., message=...)` is the call form.
- **Deploy is a library API too.** Default-on cleanup changes behavior for direct `deploy()` callers; opt-out parameters and README documentation are required.

---

## Constraints Analysis

### Technical Constraints

- Python `>=3.10,<3.15`; CI matrix 3.10 → 3.13; `prefect = "^3.2.0"`, installed dev environment 3.6.25.
- CI regression job pins `prefect~3.2.0` and runs the full test suite (`alfred ci:regression`). Only APIs present in 3.2.0 may be used: `read_flow_runs`, `set_flow_run_state`, `FlowRunFilterStateName`, `StateType`, `FlowRun.work_pool_name` all exist there.
- `mypy src` runs in CI (`alfred lint`), so new modules need complete type hints.
- The library never runs a worker; it can only mutate states through the API.

### Business Constraints

- Cancelled runs are not replayed automatically. Past intervals are lost unless backfilled; the README and task risks state this.
- The deploy must remain usable on a healthy pool: a clean pool produces two empty queries and no cancellation.

### Organizational Constraints

- No `AGENTS.md`, no `harness/`, no `CLAUDE.md` in the repository.
- Test layout is enforced by `alfred/tests.py`: `tests/units`, `tests/integrations`, `tests/acceptances`.
- Prefect version matrix is maintained by `.github/workflows/prefect-ci.yml` and `alfred/ci.py::ci:regression`.

---

## Testing Conventions

Discovered from: `alfred/tests.py`, `alfred/ci.py`, `alfred/lint.py`, `.github/workflows/ci.yml`, `.github/workflows/prefect-ci.yml`, `pyproject.toml` (`[tools.fixtup]`), `tests/fixture/prefect/`, `tests/fixture/fake_flow/`, existing tests in `tests/units`, `tests/integrations`, `tests/acceptances`. No `AGENTS.md` chain, no harness, no test-folder README with a declared purpose (only `.pytest_cache` READMEs).

| Category (project name) | Directory | Runner command | Convention source |
|-------------------------|-----------|----------------|-------------------|
| units | `tests/units/` | `poetry run alfred tests:units` (pytest `tests/units`) | `alfred/tests.py` |
| integrations | `tests/integrations/` | `poetry run alfred tests:integrations` (pytest `tests/integrations`) | `alfred/tests.py` |
| acceptances | `tests/acceptances/` | `poetry run alfred tests:acceptances` (pytest `tests/acceptances`) | `alfred/tests.py` |

- **Category names**: units, integrations, acceptances (the project's own names in `alfred/tests.py`).
- **Naming / AAA / docstring**: `test_<action>_should_<expected>` (`test_deploy_should_list_deployments_of_flows_for_prefect`, `test_register_should_come_after_flow`); `# Arrange`, `# Act`, `# Assert` comments; no pytest docstrings.
- **Fixture & fake policy**: `fixtup` fixtures in `tests/fixture/`: `prefect` (docker Prefect server on port 42000) and `fake_flow` (sample flows). Integration and acceptance tests exercise a real server; assertions go through `requests` or the SDK.
- **Anti-mock rule observed**: existing tests never mock the Prefect client; they start the real server. `prefect.testing.fixtures` cannot be reused downstream: it requires `unused_tcp_port_factory` and `test_database_connection_url`, which Prefect does not ship, and its autouse `hosted_api_server` would target the user's default Prefect database. Unit tests therefore use a small recording fake client for selection/cancellation logic, while the real client and filters are covered by integration tests against the docker server. The fake replaces the external API boundary, it does not stub the module under test.
- **Fallback notes**: no category was missing. `tests/integrations/README.md` does not exist; the category purpose is read from `alfred/tests.py` and `tests/integrations/test_deploybook.py`.

---

## Technical Options

| Option | Pros | Cons | Codebase Alignment | Recommendation |
|--------|------|------|-------------------|----------------|
| A. Cleanup inside `core/deploy.py` with functions in a new `core/flowrun.py` | Matches thin-CLI pattern; testable in isolation; one place for both rules | One more module | High | Y |
| B. Cleanup in `deploybook.py` | Fewer layers | Business logic in the facade; harder to unit test | Low | N |
| C. Raw REST calls with `requests` | No client coupling | Reimplements filters, pagination, states; diverges from existing SDK usage | Low | N |

---

## Open Questions

None. Scope was confirmed with the user: every `PENDING` run and every `Late` run of the work pools declared in the deploy book, unconditional, with per-family opt-out flags.

---

## Preliminary Recommendation

**Recommended Option**: A — `core/flowrun.py` with `cancel_pending_flow_runs` and `cancel_late_flow_runs`, called from `deploy()` before the `deployment.apply()` loop.

**Justification**:
- Keeps the CLI thin and the selection rules in one testable module.
- Uses the official sync client, filters and pagination, consistent with `to_deployment().apply()`.
- Re-reads each run before forcing `CANCELLED`, so a run that became `RUNNING` is skipped.

**Next Steps**:
1. Implement both functions with paging and race guard.
2. Wire `clean_pending` / `cancel_late` through `deploy()`, `deploybook.deploy()` and the CLI.
3. Cover units with a recording fake client, integrations and acceptances with the docker `prefect` fixture.

---

## Files Analyzed

- `src/prefect_streamline/core/deploy.py` - deploy entry point, health check, apply loop.
- `src/prefect_streamline/core/waiting.py` - `request_ok` used before deployments.
- `src/prefect_streamline/deploybook.py` - module facade and global book.
- `src/prefect_streamline/cli.py` - click command and options.
- `tests/units/test_deploy.py` - register behavior and `use_dedicated_deploybook`.
- `tests/units/core/test_deploy.py` - `DeployFlow.format` unit test.
- `tests/integrations/test_deploybook.py` - real-server deploy test with fixtup.
- `tests/acceptances/test_cli.py` - CLI tests with `CliRunner` and `fake_flow`.
- `tests/fixture/prefect/` - docker server fixture, `.env`, hooks.
- `tests/fixture/fake_flow/fake_flow.py` - sample flow with interval schedules.
- `alfred/tests.py`, `alfred/ci.py`, `alfred/lint.py` - runners and regression matrix.
- `.github/workflows/ci.yml`, `.github/workflows/prefect-ci.yml` - Prefect 3.2.0 regression.
- `pyproject.toml` - dependencies, mypy, fixtup configuration.
- `prefect/client/orchestration/_flow_runs/client.py` (installed 3.6.25) - sync client methods and signatures.
- `prefect/client/schemas/filters.py`, `prefect/client/schemas/objects.py` - filters, `StateType`, `FlowRun.work_pool_name`.
- `prefect/workers/base.py`, `prefect/workers/process.py` - PENDING submission and `infrastructure_pid`.

---

## Research Notes

- Production evidence: 21 `PENDING` runs from 2026-11-26 18:16 → 2026-11-27 10:16 with PIDs 94→187, and 231 `Late` runs; concurrency limit 4 on both the `default` work queue and `pool.process`.
- `read_flow_runs` accepts `sort`; not needed, but paging must rely on the raw page length, not on the client-side pool filter, otherwise a full page of foreign-pool runs stops the loop early.
- The integration test `test_deploy_should_list_deployments_of_flows_for_prefect` calls `deploybook.deploy()` on an empty server. Cleanup adds two empty queries; the assertions on deployments stay valid.
- `Cancelled` sets `state_name` to `"Cancelled"` by default; the explicit `name=` in the plan is redundant but harmless.

---

*Last updated: 2026-12-01*
*Status: draft*
