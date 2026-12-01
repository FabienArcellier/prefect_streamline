import datetime
import os
import sys
import uuid

import pytest
from fixtup import fixtup
import requests

ROOT_DIR = os.path.realpath(os.path.join(__file__, '..', '..', '..'))


def _create_probe_flow_runs():
    """
    Create one PENDING, one RUNNING and one Late run through the real Prefect API.
    """
    from prefect import flow
    from prefect.client.orchestration import get_client
    from prefect.states import Pending, Running, Scheduled

    @flow(name=f"probe_{uuid.uuid4().hex[:8]}")
    def probe():
        pass

    with get_client(sync_client=True) as client:
        pending = client.create_flow_run(probe, name="probe-pending")
        client.set_flow_run_state(pending.id, Pending(), force=True)

        running = client.create_flow_run(probe, name="probe-running")
        client.set_flow_run_state(running.id, Running(), force=True)

        late = client.create_flow_run(probe, name="probe-late")
        client.set_flow_run_state(
            late.id,
            Scheduled(
                name="Late",
                scheduled_start_time=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1),
            ),
            force=True,
        )

        return pending.id, running.id, late.id


def _read_state_type(flow_run_id):
    from prefect.client.orchestration import get_client

    with get_client(sync_client=True) as client:
        return client.read_flow_run(flow_run_id).state.type


@pytest.mark.filterwarnings("ignore:A flow named")
def test_deploy_should_list_deployments_of_flows_for_prefect():
    with fixtup.up('prefect'):
        with fixtup.up('fake_flow'):
            # We have to import the module after starting the environment
            # because Prefect will import the API url at the import
            # time. We need to set the environment variable before.
            from prefect_streamline import deploybook

            cwd = os.getcwd()
            sys.path.insert(0, cwd)
            deploybook.import_path(os.path.join(cwd, 'fake_flow.py'))

            # Acts
            deploybook.deploy()

            # Assert
            api_url = os.getenv('PREFECT_API_URL', 'http://localhost:42000/api')
            response = requests.post(f'{api_url}/deployments/filter', headers={
                'Content-Type': 'application/json',
            }, json={})
            deployments = response.json()
            assert len(deployments) == 2
            assert deployments[0]['entrypoint'] == 'fake_flow.myflow3'
            assert deployments[0]['name'] == 'hello2'
            assert deployments[1]['entrypoint'] == 'fake_flow.myflow3'
            assert deployments[1]['name'] == 'main'


@pytest.mark.filterwarnings("ignore:A flow named")
def test_deploy_should_cancel_pending_running_and_late_flow_runs():
    with fixtup.up('prefect'):
        with fixtup.up('fake_flow'):
            # Arrange
            from prefect_streamline import deploybook

            cwd = os.getcwd()
            sys.path.insert(0, cwd)
            deploybook.import_path(os.path.join(cwd, 'fake_flow.py'))
            pending_id, running_id, late_id = _create_probe_flow_runs()

            # Act
            deploybook.deploy()

            # Assert
            assert _read_state_type(pending_id) == 'CANCELLED'
            assert _read_state_type(running_id) == 'CANCELLED'
            assert _read_state_type(late_id) == 'CANCELLED'


@pytest.mark.filterwarnings("ignore:A flow named")
def test_deploy_should_keep_flow_runs_when_cleanup_is_disabled():
    with fixtup.up('prefect'):
        with fixtup.up('fake_flow'):
            # Arrange
            from prefect_streamline import deploybook

            cwd = os.getcwd()
            sys.path.insert(0, cwd)
            deploybook.import_path(os.path.join(cwd, 'fake_flow.py'))
            pending_id, running_id, late_id = _create_probe_flow_runs()

            # Act
            deploybook.deploy(clean_pending=False, cancel_running=False, cancel_late=False)

            # Assert
            assert _read_state_type(pending_id) == 'PENDING'
            assert _read_state_type(running_id) == 'RUNNING'
            assert _read_state_type(late_id) == 'SCHEDULED'
