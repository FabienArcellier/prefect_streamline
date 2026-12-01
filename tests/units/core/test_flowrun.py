from typing import Dict, List, Optional
from uuid import UUID, uuid4

from prefect.client.schemas.filters import FlowRunFilter
from prefect.client.schemas.objects import FlowRun, StateType
from prefect.states import Completed, Pending, Running, Scheduled, State

from prefect_streamline.core import flowrun


def _flow_run(state: State, work_pool_name: Optional[str] = "pool.process",
              flow_run_id: Optional[UUID] = None) -> FlowRun:
    return FlowRun(
        id=flow_run_id or uuid4(),
        flow_id=uuid4(),
        state=state,
        work_pool_name=work_pool_name,
    )


class RecordingClient:
    """
    Records the calls made by the cleanup and behaves like the flow run API.
    """

    def __init__(self, flow_runs: List[FlowRun],
                 current_states: Optional[Dict[UUID, FlowRun]] = None):
        self.flow_runs = flow_runs
        self.current_states = current_states or {}
        self.read_filters: List[FlowRunFilter] = []
        self.read_offsets: List[int] = []
        self.checked_ids: List[UUID] = []
        self.set_calls: List[tuple] = []

    def read_flow_runs(self, *, flow_run_filter: FlowRunFilter,
                       limit: int = 200, offset: int = 0) -> List[FlowRun]:
        self.read_filters.append(flow_run_filter)
        self.read_offsets.append(offset)
        matching = [flow_run for flow_run in self.flow_runs
                    if self._matches(flow_run, flow_run_filter)]
        return matching[offset:offset + limit]

    def read_flow_run(self, flow_run_id: UUID) -> FlowRun:
        self.checked_ids.append(flow_run_id)
        if flow_run_id in self.current_states:
            return self.current_states[flow_run_id]
        return next(flow_run for flow_run in self.flow_runs if flow_run.id == flow_run_id)

    def set_flow_run_state(self, flow_run_id: UUID, state: State, force: bool = False):
        self.set_calls.append((flow_run_id, state, force))

    @staticmethod
    def _matches(flow_run: FlowRun, flow_run_filter: FlowRunFilter) -> bool:
        state_filter = flow_run_filter.state
        if state_filter.type is not None and state_filter.type.any_ is not None:
            if flow_run.state.type not in state_filter.type.any_:
                return False
        if state_filter.name is not None and state_filter.name.any_ is not None:
            if flow_run.state.name not in state_filter.name.any_:
                return False
        return True


def test_cancel_pending_flow_runs_should_cancel_every_pending_run_of_managed_pools():
    # Arrange
    pending = _flow_run(Pending())
    foreign = _flow_run(Pending(), work_pool_name="pool.other")
    scheduled = _flow_run(Scheduled())
    running = _flow_run(Running())
    client = RecordingClient([pending, foreign, scheduled, running])

    # Act
    cancelled = flowrun.cancel_pending_flow_runs(client, ["pool.process"])

    # Assert
    assert cancelled == [pending.id]
    assert client.checked_ids == [pending.id]
    assert len(client.set_calls) == 1
    flow_run_id, state, force = client.set_calls[0]
    assert flow_run_id == pending.id
    assert state.type == StateType.CANCELLED
    assert state.name == "Cancelled"
    assert state.message == flowrun.PENDING_MESSAGE
    assert force is True


def test_cancel_pending_flow_runs_should_manage_every_pool_when_none_is_declared():
    # Arrange
    default_pool = _flow_run(Pending(), work_pool_name=None)
    named_pool = _flow_run(Pending())
    client = RecordingClient([default_pool, named_pool])

    # Act
    cancelled = flowrun.cancel_pending_flow_runs(client)

    # Assert
    assert cancelled == [default_pool.id, named_pool.id]


def test_cancel_pending_flow_runs_should_scan_past_a_full_page_of_foreign_runs():
    # Arrange
    foreign_runs = [_flow_run(Pending(), work_pool_name="pool.other") for _ in range(200)]
    managed = _flow_run(Pending())
    client = RecordingClient(foreign_runs + [managed])

    # Act
    cancelled = flowrun.cancel_pending_flow_runs(client, ["pool.process"])

    # Assert
    assert cancelled == [managed.id]
    assert client.read_offsets == [0, 200]


def test_cancel_pending_flow_runs_should_skip_a_run_that_left_pending_state():
    # Arrange
    pending = _flow_run(Pending())
    running = _flow_run(Running(), flow_run_id=pending.id)
    client = RecordingClient([pending], current_states={pending.id: running})

    # Act
    cancelled = flowrun.cancel_pending_flow_runs(client, ["pool.process"])

    # Assert
    assert cancelled == []
    assert client.set_calls == []


def test_cancel_running_flow_runs_should_cancel_every_running_run_of_managed_pools():
    # Arrange
    running = _flow_run(Running())
    foreign = _flow_run(Running(), work_pool_name="pool.other")
    pending = _flow_run(Pending())
    client = RecordingClient([running, foreign, pending])

    # Act
    cancelled = flowrun.cancel_running_flow_runs(client, ["pool.process"])

    # Assert
    assert cancelled == [running.id]
    flow_run_id, state, force = client.set_calls[0]
    assert flow_run_id == running.id
    assert state.type == StateType.CANCELLED
    assert state.name == "Cancelled"
    assert state.message == flowrun.RUNNING_MESSAGE
    assert force is True


def test_cancel_running_flow_runs_should_skip_a_run_that_left_running_state():
    # Arrange
    running = _flow_run(Running())
    completed = _flow_run(Completed(), flow_run_id=running.id)
    client = RecordingClient([running], current_states={running.id: completed})

    # Act
    cancelled = flowrun.cancel_running_flow_runs(client, ["pool.process"])

    # Assert
    assert cancelled == []
    assert client.set_calls == []


def test_cancel_late_flow_runs_should_cancel_only_late_runs_of_managed_pools():
    # Arrange
    late = _flow_run(Scheduled(name="Late"))
    foreign = _flow_run(Scheduled(name="Late"), work_pool_name="pool.other")
    scheduled = _flow_run(Scheduled(name="Scheduled"))
    client = RecordingClient([late, foreign, scheduled])

    # Act
    cancelled = flowrun.cancel_late_flow_runs(client, ["pool.process"])

    # Assert
    assert cancelled == [late.id]
    flow_run_id, state, force = client.set_calls[0]
    assert flow_run_id == late.id
    assert state.type == StateType.CANCELLED
    assert state.message == flowrun.LATE_MESSAGE
    assert force is True


def test_clean_flow_runs_should_cancel_pending_then_running_then_late():
    # Arrange
    pending = _flow_run(Pending())
    running = _flow_run(Running())
    late = _flow_run(Scheduled(name="Late"))
    client = RecordingClient([pending, running, late])

    # Act
    cancelled = flowrun.clean_flow_runs(client, ["pool.process"])

    # Assert
    assert cancelled == [pending.id, running.id, late.id]
    assert client.read_filters[0].state.type.any_ == [StateType.PENDING]
    assert client.read_filters[1].state.type.any_ == [StateType.RUNNING]
    assert client.read_filters[2].state.type.any_ == [StateType.SCHEDULED]
    assert client.read_filters[2].state.name.any_ == ["Late"]
    assert [call[0] for call in client.set_calls] == [pending.id, running.id, late.id]


def test_clean_flow_runs_should_skip_pending_when_clean_pending_is_disabled():
    # Arrange
    pending = _flow_run(Pending())
    running = _flow_run(Running())
    late = _flow_run(Scheduled(name="Late"))
    client = RecordingClient([pending, running, late])

    # Act
    cancelled = flowrun.clean_flow_runs(client, ["pool.process"], clean_pending=False)

    # Assert
    assert cancelled == [running.id, late.id]
    assert [call[0] for call in client.set_calls] == [running.id, late.id]


def test_clean_flow_runs_should_skip_running_when_cancel_running_is_disabled():
    # Arrange
    pending = _flow_run(Pending())
    running = _flow_run(Running())
    late = _flow_run(Scheduled(name="Late"))
    client = RecordingClient([pending, running, late])

    # Act
    cancelled = flowrun.clean_flow_runs(client, ["pool.process"], cancel_running=False)

    # Assert
    assert cancelled == [pending.id, late.id]
    assert [call[0] for call in client.set_calls] == [pending.id, late.id]


def test_clean_flow_runs_should_skip_late_when_cancel_late_is_disabled():
    # Arrange
    pending = _flow_run(Pending())
    running = _flow_run(Running())
    late = _flow_run(Scheduled(name="Late"))
    client = RecordingClient([pending, running, late])

    # Act
    cancelled = flowrun.clean_flow_runs(client, ["pool.process"], cancel_late=False)

    # Assert
    assert cancelled == [pending.id, running.id]
    assert [call[0] for call in client.set_calls] == [pending.id, running.id]


def test_clean_flow_runs_should_cancel_only_late_when_pending_and_running_are_disabled():
    # Arrange
    pending = _flow_run(Pending())
    running = _flow_run(Running())
    late = _flow_run(Scheduled(name="Late"))
    client = RecordingClient([pending, running, late])

    # Act
    cancelled = flowrun.clean_flow_runs(
        client,
        ["pool.process"],
        clean_pending=False,
        cancel_running=False,
    )

    # Assert
    assert cancelled == [late.id]
    assert [call[0] for call in client.set_calls] == [late.id]
    assert len(client.read_filters) == 1


def test_clean_flow_runs_should_cancel_only_running_when_pending_and_late_are_disabled():
    # Arrange
    pending = _flow_run(Pending())
    running = _flow_run(Running())
    late = _flow_run(Scheduled(name="Late"))
    client = RecordingClient([pending, running, late])

    # Act
    cancelled = flowrun.clean_flow_runs(
        client,
        ["pool.process"],
        clean_pending=False,
        cancel_late=False,
    )

    # Assert
    assert cancelled == [running.id]
    assert [call[0] for call in client.set_calls] == [running.id]
    assert len(client.read_filters) == 1


def test_clean_flow_runs_should_cancel_only_pending_when_running_and_late_are_disabled():
    # Arrange
    pending = _flow_run(Pending())
    running = _flow_run(Running())
    late = _flow_run(Scheduled(name="Late"))
    client = RecordingClient([pending, running, late])

    # Act
    cancelled = flowrun.clean_flow_runs(
        client,
        ["pool.process"],
        cancel_running=False,
        cancel_late=False,
    )

    # Assert
    assert cancelled == [pending.id]
    assert [call[0] for call in client.set_calls] == [pending.id]
    assert len(client.read_filters) == 1


def test_clean_flow_runs_should_do_nothing_when_all_cleanups_are_disabled():
    # Arrange
    client = RecordingClient([_flow_run(Pending())])

    # Act
    cancelled = flowrun.clean_flow_runs(
        client,
        ["pool.process"],
        clean_pending=False,
        cancel_running=False,
        cancel_late=False,
    )

    # Assert
    assert cancelled == []
    assert client.read_filters == []
