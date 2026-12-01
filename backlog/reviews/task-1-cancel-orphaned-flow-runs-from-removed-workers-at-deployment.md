# Code Review: task-1-cancel-orphaned-flow-runs-from-removed-workers-at-deployment

**Task**: `backlog/tasks/task-1-cancel-orphaned-flow-runs-from-removed-workers-at-deployment.md`
**Branch**: `master`
**Base**: `master (uncommitted working tree)`
**Date**: 2026-12-01
**Files reviewed**: 10
**Auto-fixed**: 3
**Questions**: 1
**Verification**: `poetry run pytest tests/units/core/test_flowrun.py` - pass
**Verification**: `poetry run pytest tests/integrations/test_deploybook.py` - pass
**Verification**: `poetry run pytest tests/acceptances/test_cli.py -k "pending or late"` - pass
**Verification**: `poetry run mypy src` - pass
**Verification**: `poetry run alfred ci` - pass
**Verdict**: APPROVE

## Auto-fix logs

- **Required** | `tests/acceptances/test_cli.py` | Renamed the two new tests so the task runner selects them. `poetry run pytest tests/acceptances/test_cli.py -k "pending or late"` passes.
- **Nit** | `src/prefect_streamline/core/deploy.py` | Removed the unused `logging` import and module logger. `poetry run mypy src` passes.
- **Nit** | `src/prefect_streamline/core/flowrun.py` | Moved the `PoolNames` alias below the import block. `poetry run mypy src` passes.

## Human in the loop + decision

- **Required** | `src/prefect_streamline/core/deploy.py:99` | **Question**: Should a mixed book also clean the default pool?
  - **Options**: include `None` whenever a flow declares no pool (recommended) / keep declared pools only
  - **Decision**: do it for every pool
  - **Action**: keep `None` in the pool set; document the default pool rule.
