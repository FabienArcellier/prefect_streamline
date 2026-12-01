"""
This module cleans the flow runs that a deployment leaves behind in a work pool.

A flow run submitted to a worker stays ``PENDING`` when the worker dies before
reporting a state. It keeps consuming a concurrency slot forever. A run still
``RUNNING`` executes code submitted before the deployment. A run whose scheduled
start is missed stays ``Late`` and never executes. The three populations are
cancelled when a deploy book is applied.

>>> from prefect.client.orchestration import get_client
>>> with get_client(sync_client=True) as client:
>>>     clean_flow_runs(client, work_pool_names=["pool.process"])
"""
import logging
from typing import TYPE_CHECKING, Callable, FrozenSet, Iterable, List, Optional
from uuid import UUID

from prefect.client.schemas.filters import (
    FlowRunFilter,
    FlowRunFilterState,
    FlowRunFilterStateName,
    FlowRunFilterStateType,
)
from prefect.client.schemas.objects import FlowRun, StateType
from prefect.states import Cancelled

if TYPE_CHECKING:
    from prefect.client.orchestration import SyncPrefectClient

PoolNames = Optional[Iterable[Optional[str]]]

logger = logging.getLogger(__name__)

PAGE_SIZE = 200

PENDING_MESSAGE = "Cancelled by prefect-streamline: PENDING run cleared at deployment"
RUNNING_MESSAGE = "Cancelled by prefect-streamline: running run cleared at deployment"
LATE_MESSAGE = "Cancelled by prefect-streamline: late run cleared at deployment"


def _managed_pool_names(work_pool_names: PoolNames) -> Optional[FrozenSet[Optional[str]]]:
    if work_pool_names is None:
        return None

    return frozenset(work_pool_names)


def _read_flow_runs(
        client: "SyncPrefectClient",
        flow_run_filter: FlowRunFilter,
        work_pool_names: Optional[FrozenSet[Optional[str]]]) -> List[FlowRun]:
    """
    Read every flow run matching the filter.

    The server page size is bounded, so the scan follows ``offset`` until a short
    page. The pool filter is applied client-side and never shortens the page
    used to decide whether another page exists.
    """
    flow_runs: List[FlowRun] = []
    offset = 0
    while True:
        page = client.read_flow_runs(
            flow_run_filter=flow_run_filter,
            limit=PAGE_SIZE,
            offset=offset,
        )
        flow_runs.extend(
            flow_run for flow_run in page
            if work_pool_names is None or flow_run.work_pool_name in work_pool_names
        )
        if len(page) < PAGE_SIZE:
            return flow_runs
        offset += PAGE_SIZE


def _cancel_flow_runs(
        client: "SyncPrefectClient",
        flow_runs: List[FlowRun],
        is_cancellable: Callable[[FlowRun], bool],
        message: str) -> List[UUID]:
    cancelled: List[UUID] = []
    for flow_run in flow_runs:
        current = client.read_flow_run(flow_run.id)
        if not is_cancellable(current):
            logger.info(
                "skip flow run %s: state is now %s",
                current.id,
                current.state.name if current.state is not None else None,
            )
            continue

        client.set_flow_run_state(
            current.id,
            Cancelled(name="Cancelled", message=message),
            force=True,
        )
        cancelled.append(current.id)

    return cancelled


def cancel_pending_flow_runs(
        client: "SyncPrefectClient",
        work_pool_names: PoolNames = None) -> List[UUID]:
    """
    Cancel every ``PENDING`` flow run of the managed work pools.
    """
    flow_run_filter = FlowRunFilter(
        state=FlowRunFilterState(type=FlowRunFilterStateType(any_=[StateType.PENDING])),
    )
    flow_runs = _read_flow_runs(
        client,
        flow_run_filter,
        _managed_pool_names(work_pool_names),
    )

    return _cancel_flow_runs(
        client,
        flow_runs,
        lambda flow_run: flow_run.state is not None and flow_run.state.type == StateType.PENDING,
        PENDING_MESSAGE,
    )


def cancel_running_flow_runs(
        client: "SyncPrefectClient",
        work_pool_names: PoolNames = None) -> List[UUID]:
    """
    Cancel every ``RUNNING`` flow run of the managed work pools.
    """
    flow_run_filter = FlowRunFilter(
        state=FlowRunFilterState(type=FlowRunFilterStateType(any_=[StateType.RUNNING])),
    )
    flow_runs = _read_flow_runs(
        client,
        flow_run_filter,
        _managed_pool_names(work_pool_names),
    )

    return _cancel_flow_runs(
        client,
        flow_runs,
        lambda flow_run: flow_run.state is not None and flow_run.state.type == StateType.RUNNING,
        RUNNING_MESSAGE,
    )


def cancel_late_flow_runs(
        client: "SyncPrefectClient",
        work_pool_names: PoolNames = None) -> List[UUID]:
    """
    Cancel every ``Late`` flow run of the managed work pools.
    """
    flow_run_filter = FlowRunFilter(
        state=FlowRunFilterState(
            type=FlowRunFilterStateType(any_=[StateType.SCHEDULED]),
            name=FlowRunFilterStateName(any_=["Late"]),
        ),
    )
    flow_runs = _read_flow_runs(
        client,
        flow_run_filter,
        _managed_pool_names(work_pool_names),
    )

    return _cancel_flow_runs(
        client,
        flow_runs,
        lambda flow_run: flow_run.state is not None
        and flow_run.state.type == StateType.SCHEDULED
        and flow_run.state.name == "Late",
        LATE_MESSAGE,
    )


def clean_flow_runs(
        client: "SyncPrefectClient",
        work_pool_names: PoolNames = None,
        clean_pending: bool = True,
        cancel_running: bool = True,
        cancel_late: bool = True) -> List[UUID]:
    """
    Cancel the ``PENDING`` runs first, then the ``RUNNING`` runs, then the ``Late`` runs.
    """
    cancelled: List[UUID] = []
    if clean_pending:
        for flow_run_id in cancel_pending_flow_runs(client, work_pool_names):
            logger.info("cancelled PENDING flow run %s", flow_run_id)
            cancelled.append(flow_run_id)

    if cancel_running:
        for flow_run_id in cancel_running_flow_runs(client, work_pool_names):
            logger.info("cancelled running flow run %s", flow_run_id)
            cancelled.append(flow_run_id)

    if cancel_late:
        for flow_run_id in cancel_late_flow_runs(client, work_pool_names):
            logger.info("cancelled late flow run %s", flow_run_id)
            cancelled.append(flow_run_id)

    return cancelled
