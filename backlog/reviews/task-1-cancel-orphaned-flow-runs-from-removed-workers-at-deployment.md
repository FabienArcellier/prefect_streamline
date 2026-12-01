# Code Review: task-1-cancel-orphaned-flow-runs-from-removed-workers-at-deployment

**Task**: `backlog/tasks/task-1-cancel-orphaned-flow-runs-from-removed-workers-at-deployment.md`
**Branch**: `master`
**Base**: `master (uncommitted working tree)`
**Date**: 2026-12-01
**Files reviewed**: 9
**Auto-fixed**: 3
**Questions**: 0
**Verification**: `poetry run pytest tests/units/core/test_flowrun.py` - pass
**Verification**: `poetry run pytest tests/integrations/test_deploybook.py` - pass
**Verification**: `poetry run pytest tests/acceptances/test_cli.py -k "pending or late"` - pass
**Verification**: `poetry run alfred ci` - pass
**Verdict**: APPROVE

## Auto-fix logs

- **Required** | `tests/units/core/test_flowrun.py` | Added the three missing pairwise flag tests: only Late, only RUNNING, only PENDING. `poetry run pytest tests/units/core/test_flowrun.py` passes.
- **Optional** | `README.md` | The RUNNING bullet no longer claims the process is aborted. It states the run holds a slot the new worker needs. `poetry run alfred ci` passes.
- **Nit** | `tests/integrations/test_deploybook.py` | Renamed the test to `test_deploy_should_cancel_pending_running_and_late_flow_runs`. `poetry run pytest tests/integrations/test_deploybook.py` passes.

## Human in the loop + decision

- None.
