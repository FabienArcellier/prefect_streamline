import contextlib
import os

import pytest
from fixtup import fixtup

from prefect_streamline.cli import cli
from click.testing import CliRunner

ROOT_DIR = os.path.realpath(os.path.join(__file__, '..', '..', '..'))


@pytest.mark.filterwarnings("ignore:A flow named")
def test_deploy_should_list_deployments_of_flows():
    with fixtup.up('fake_flow'):
        cwd = os.getcwd()
        runner = CliRunner()

        result = runner.invoke(cli, ['deploy', '-l', os.path.join(cwd, 'fake_flow.py')])
        assert result.exit_code == 0
        assert 'myflow3 (name:main, interval:60)\n' in result.output


@pytest.mark.filterwarnings("ignore:A flow named")
def test_deploy_should_discover_deployments_of_flows():
    with fixtup.up('fake_flow'):
        cwd = os.getcwd()
        runner = CliRunner()

        result = runner.invoke(cli, ['deploy', '-l', '--discover', cwd])
        assert result.exit_code == 0
        assert 'myflow3 (name:main, interval:60)\n' in result.output


def test_deploy_should_expose_pending_running_and_late_cleanup_options():
    # Arrange
    runner = CliRunner()

    # Act
    result = runner.invoke(cli, ['deploy', '--help'])

    # Assert
    assert result.exit_code == 0
    assert '--clean-pending / --no-clean-pending' in result.output
    assert '--cancel-running / --no-cancel-running' in result.output
    assert '--cancel-late / --no-cancel-late' in result.output


@pytest.mark.filterwarnings("ignore:A flow named")
def test_deploy_should_cancel_or_keep_pending_running_and_late_runs_according_to_flags():
    import datetime
    import uuid

    from prefect import flow
    from prefect.client.orchestration import get_client
    from prefect.states import Pending, Running, Scheduled

    def create_probe_flow_runs():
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

    def read_state_type(flow_run_id):
        with get_client(sync_client=True) as client:
            return client.read_flow_run(flow_run_id).state.type

    with fixtup.up('prefect'):
        with fixtup.up('fake_flow'):
            # Arrange
            cwd = os.getcwd()
            runner = CliRunner()
            pending_id, running_id, late_id = create_probe_flow_runs()

            # Act
            result = runner.invoke(cli, ['deploy', '--no-clean-pending', '--no-cancel-running',
                                         '--no-cancel-late', os.path.join(cwd, 'fake_flow.py')])

            # Assert
            assert result.exit_code == 0
            assert read_state_type(pending_id) == 'PENDING'
            assert read_state_type(running_id) == 'RUNNING'
            assert read_state_type(late_id) == 'SCHEDULED'

            # Act
            result = runner.invoke(cli, ['deploy', os.path.join(cwd, 'fake_flow.py')])

            # Assert
            assert result.exit_code == 0
            assert read_state_type(pending_id) == 'CANCELLED'
            assert read_state_type(running_id) == 'CANCELLED'
            assert read_state_type(late_id) == 'CANCELLED'



