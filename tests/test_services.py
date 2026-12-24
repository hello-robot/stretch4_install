"""Tests of stretch_update_services' zenoh, user service and power checks, with systemd replaced by fakes."""

import os
from pathlib import Path
import subprocess
from unittest import mock

import pytest

from stretch4_install.updaters import services
from stretch4_install.updaters.base import (
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_UPDATE,
    UpdateItem,
)
from stretch4_install.updaters.services import ServicesUpdater


@pytest.fixture
def updater(tmp_path: Path) -> ServicesUpdater:
    """
    A services updater for user 'robot' whose home is a temporary folder with a built workspace.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        The updater.
    """
    (tmp_path / 'ament_ws' / 'install').mkdir(parents=True)
    (tmp_path / 'ament_ws' / 'install' / 'setup.bash').write_text('')
    updater = ServicesUpdater()
    updater.user, updater.home = 'robot', str(tmp_path)
    return updater


def check_zenoh(updater: ServicesUpdater, tmp_path: Path, unit: str | None, enabled: str = 'enabled',
                active: str = 'active'):
    """
    Run the zenoh router check against a fake installed unit file.

    Args:
        updater: The updater.
        tmp_path: Folder for the fake unit file.
        unit: The installed unit file's content, or None if it isn't installed.
        enabled: What systemctl is-enabled reports.
        active: What systemctl is-active reports.

    Returns:
        The zenoh item.
    """
    path = tmp_path / 'zenoh.service'
    if unit is not None:
        path.write_text(unit)
    with mock.patch.object(services, 'ZENOH_UNIT_PATH', str(path)), \
            mock.patch.object(services, 'unit_state', return_value=(enabled, active)):
        return updater._check_zenoh()


def test_zenoh_router(updater: ServicesUpdater, tmp_path: Path) -> None:
    """
    The zenoh unit is installed when missing, reinstalled when it differs or is disabled, and current otherwise.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    current = services.render_zenoh_unit('robot', str(tmp_path))
    assert check_zenoh(updater, tmp_path, None).status == STATUS_MISSING
    assert check_zenoh(updater, tmp_path, current).status == STATUS_OK
    assert check_zenoh(updater, tmp_path, current, enabled='disabled').status == STATUS_UPDATE
    stale = check_zenoh(updater, tmp_path, current + '\n# old\n')
    assert (stale.status, stale.action) == (STATUS_UPDATE, 'Install')


def test_zenoh_router_of_another_user(updater: ServicesUpdater, tmp_path: Path) -> None:
    """
    A router installed by another user serves everyone, so it is left alone.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    item = check_zenoh(updater, tmp_path, '[Service]\nUser=hello-robot\n')
    assert (item.status, item.action) == (STATUS_OK, '')
    assert 'hello-robot' in item.detail


def test_zenoh_router_needs_workspace(updater: ServicesUpdater, tmp_path: Path) -> None:
    """
    Without a built ROS workspace the router can't be installed; it is reported, not installed.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    (tmp_path / 'ament_ws' / 'install' / 'setup.bash').unlink()
    item = check_zenoh(updater, tmp_path, None)
    assert (item.status, item.action) == (STATUS_INFO, '')
    assert 'stretch_update_ros_workspace' in item.detail


@pytest.mark.parametrize('owner', ['robot', 'hello-robot'])
def test_zenoh_router_not_running(updater: ServicesUpdater, tmp_path: Path, owner: str) -> None:
    """
    An installed, enabled router that isn't running is offered a start, whichever user installed it.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.
        owner: The user the installed router runs as.

    Returns:
        None.
    """
    unit = services.render_zenoh_unit('robot', str(tmp_path)) if owner == 'robot' else f'[Service]\nUser={owner}\n'
    item = check_zenoh(updater, tmp_path, unit, active='failed')
    assert (item.status, item.action) == (STATUS_UPDATE, services.ACTION_START)
    assert 'failed' in item.detail and 'sudo systemctl restart ' + services.ZENOH_UNIT in item.detail


@pytest.mark.parametrize('state, tool, status, action', [
    (('enabled', 'active'), True, STATUS_OK, ''),
    (('enabled', 'failed'), True, STATUS_UPDATE, services.ACTION_START),
    (('not-found', 'inactive'), True, STATUS_MISSING, 'Install'),
    (('not-found', 'inactive'), False, STATUS_ERROR, ''),
])
def test_user_service(updater: ServicesUpdater, state: tuple[str, str], tool: bool, status: str,
                      action: str) -> None:
    """
    A user service is installed when missing, started when installed but not running, and is a problem
    when the tool that installs it is missing.

    Args:
        updater: The updater fixture.
        state: What systemctl --user reports (is-enabled, is-active).
        tool: Whether the installing command is on PATH.
        status: The expected item status.
        action: The expected item action.

    Returns:
        None.
    """
    with mock.patch.object(services, 'unit_state', return_value=state), \
            mock.patch('shutil.which', return_value='/usr/bin/tool' if tool else None):
        item = updater._check_user_service(services.KEY_SERVER, 'Stretch Body Server daemon',
                                           'stretch_body_server.service', 'stretch_body_server')
    assert (item.status, item.action) == (status, action)
    if action == services.ACTION_START:
        assert 'systemctl --user restart stretch_body_server.service' in item.detail


def test_logger_install(updater: ServicesUpdater, tmp_path: Path) -> None:
    """
    Installing the logger copies its binary and unit, sets the robot id and starts it with linger.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    source = tmp_path / 'stretch-logger'
    source.write_bytes(b'logger binary\n')
    calls = tmp_path / 'calls'
    env = {**os.environ, 'HOME': str(tmp_path), 'USER': 'robot', 'HELLO_FLEET_ID': 'stretch-test',
           'BASH_FUNC_systemctl%%': '() { echo "systemctl $*" >> "$HOME/calls"; }',
           'BASH_FUNC_loginctl%%': '() { echo "loginctl $*" >> "$HOME/calls"; }',
           'BASH_FUNC_sudo%%': '() { echo "sudo $*" >> "$HOME/calls"; "$@"; }'}
    result = subprocess.run(['bash', str(updater.logger_script), str(source)], env=env,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    binary = tmp_path / 'stretch_logger' / 'bin' / 'stretch-logger'
    assert binary.read_bytes() == source.read_bytes()
    assert binary.stat().st_mode & 0o777 == 0o755
    unit = tmp_path / '.config' / 'systemd' / 'user' / 'stretch-logger.service'
    template = (updater.logger_script.parent / 'stretch-logger.service').read_text()
    assert unit.read_text() == template.replace('__HELLO_FLEET_ID__', 'stretch-test')
    assert (tmp_path / 'stretch_logger' / 'data').is_dir()
    assert calls.read_text().splitlines() == [
        'systemctl --user show-environment',
        'sudo loginctl enable-linger robot',
        'loginctl enable-linger robot',
        'systemctl --user daemon-reload',
        'systemctl --user enable stretch-logger.service',
        'systemctl --user restart stretch-logger.service',
    ]


def test_logger_remove(updater: ServicesUpdater, tmp_path: Path) -> None:
    """
    Removing the logger stops the service and deletes its unit and binary while keeping its data.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    binary = tmp_path / 'stretch_logger' / 'bin' / 'stretch-logger'
    unit = tmp_path / '.config' / 'systemd' / 'user' / 'stretch-logger.service'
    data = tmp_path / 'stretch_logger' / 'data' / 'recording'
    for path in (binary, unit, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('keep me')
    env = {**os.environ, 'HOME': str(tmp_path), 'USER': 'robot', 'HELLO_FLEET_ID': '',
           'BASH_FUNC_systemctl%%': '() { echo "systemctl $*" >> "$HOME/calls"; }',
           'BASH_FUNC_loginctl%%': '() { echo "loginctl $*" >> "$HOME/calls"; }',
           'BASH_FUNC_sudo%%': '() { echo "sudo $*" >> "$HOME/calls"; "$@"; }'}
    result = subprocess.run(['bash', str(updater.logger_script), '--remove'], env=env,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert not binary.exists()
    assert not unit.exists()
    assert data.read_text() == 'keep me'
    assert (tmp_path / 'calls').read_text().splitlines() == [
        'systemctl --user show-environment',
        'systemctl --user disable --now stretch-logger.service',
        'systemctl --user daemon-reload',
    ]


def test_logger_requires_fleet_id(updater: ServicesUpdater, tmp_path: Path) -> None:
    """
    An empty robot id in both the environment and configuration prevents installation.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    source = tmp_path / 'stretch-logger'
    source.write_bytes(b'logger binary\n')
    env = {**os.environ, 'HOME': str(tmp_path), 'USER': 'robot', 'HELLO_FLEET_ID': '',
           'BASH_FUNC_systemctl%%': '() { echo "systemctl $*" >> "$HOME/calls"; }',
           'BASH_FUNC_loginctl%%': '() { echo "loginctl $*" >> "$HOME/calls"; }',
           'BASH_FUNC_sudo%%': '() { echo "sudo $*" >> "$HOME/calls"; "$@"; }',
           'BASH_FUNC_.%%': '() { test "$1" = /etc/hello-robot/hello-robot.conf; }'}
    result = subprocess.run(['bash', str(updater.logger_script), str(source)], env=env,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode != 0
    assert 'HELLO_FLEET_ID is not set' in result.stderr
    assert not (tmp_path / 'stretch_logger').exists()
    assert not (tmp_path / '.config' / 'systemd' / 'user' / 'stretch-logger.service').exists()
    assert (tmp_path / 'calls').read_text().splitlines() == ['systemctl --user show-environment']


def test_logger_service(updater: ServicesUpdater, tmp_path: Path) -> None:
    """
    The services check includes the logger and requires its local binary, unit and linger.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    binary = str(tmp_path / 'stretch_logger' / 'bin' / 'stretch-logger')
    linger = '/var/lib/systemd/linger/robot'
    for files, state, status, action in [
        ([], ('not-found', 'inactive'), STATUS_ERROR, ''),
        ([binary, linger], ('not-found', 'inactive'), STATUS_MISSING, 'Install'),
        ([binary, linger], ('enabled', 'active'), STATUS_OK, ''),
        ([binary], ('enabled', 'active'), STATUS_UPDATE, 'Install'),
    ]:
        with mock.patch.object(services, 'user_manager_available', return_value=True), \
                mock.patch.object(services, 'unit_state', return_value=state) as unit_state, \
                mock.patch('os.path.isfile', side_effect=lambda path: path in files), \
                mock.patch('shutil.which', return_value='/usr/bin/tool'), \
                mock.patch.object(updater, '_check_zenoh'), \
                mock.patch.object(updater, '_check_ptp'), \
                mock.patch.object(updater, '_check_power', return_value=[]):
            item = next(i for i in updater.check().items if i.key == services.KEY_LOGGER)
        assert (item.status, item.action) == (status, action)
        assert item.group == services.GROUP_USER
        if action == 'Install':
            assert item.needs_terminal
        if status == STATUS_ERROR:
            assert f'bash {updater.logger_script} /path/to/stretch-logger' in item.detail
        if linger in files:
            unit_state.assert_any_call('stretch-logger.service', user=True)


@pytest.mark.parametrize('desktop, status', [(True, STATUS_UPDATE), (False, STATUS_INFO)])
def test_tray_not_running(updater: ServicesUpdater, desktop: bool, status: str) -> None:
    """
    A stopped tray is started only in a desktop session: without one (e.g. over SSH) it can't run.

    Args:
        updater: The updater fixture.
        desktop: Whether the user's graphical session is active.
        status: The expected item status.

    Returns:
        None.
    """
    with mock.patch.object(services, 'unit_state', return_value=('enabled', 'inactive')), \
            mock.patch.object(services, 'graphical_session_active', return_value=desktop):
        item = updater._check_user_service(services.KEY_TRAY, 'Stretch tray', 'stretch_tray.service', 'stretch_tray')
    assert item.status == status


def test_ptp_not_running(updater: ServicesUpdater) -> None:
    """
    Enabled PTP services that aren't running are offered a start of both units.

    Args:
        updater: The updater fixture.

    Returns:
        None.
    """
    states = {'lidar-ptp4l.service': ('enabled', 'failed'), 'lidar-phc2sys.service': ('enabled', 'inactive')}
    with mock.patch.object(services, 'unit_state', side_effect=lambda u, user=False: states[u]):
        item = updater._check_ptp()
    assert (item.status, item.action) == (STATUS_UPDATE, services.ACTION_START)
    assert 'failed/inactive' in item.detail


def test_start_not_running(updater: ServicesUpdater) -> None:
    """
    Installing a not-running service starts its units instead of reinstalling it, and says so first.

    Args:
        updater: The updater fixture.

    Returns:
        None.
    """
    user = UpdateItem(key=services.KEY_SERVER, name='Stretch Body Server daemon', status=STATUS_UPDATE,
                      group=services.GROUP_USER, action=services.ACTION_START)
    system = UpdateItem(key=services.KEY_PTP, name='Lidar PTP time sync', status=STATUS_UPDATE,
                        group=services.GROUP_SYSTEM, action=services.ACTION_START)
    assert any('will be started: Stretch Body Server daemon, Lidar PTP time sync' in n
               for n in updater.install_notes([user, system]))
    with mock.patch.object(services, 'run_command', return_value=True) as run, \
            mock.patch.object(services, 'unit_state', return_value=('enabled', 'active')):
        assert updater.apply([user, system], mock.Mock())
    commands = [c.args[0] for c in run.call_args_list]
    assert ['systemctl', '--user', 'restart', 'stretch_body_server.service'] in commands
    assert ['sudo', 'systemctl', 'restart', *services.PTP_UNITS] in commands
    assert not any('stretch_body_server' == c[0] or 'REx_ptp_manager' == c[0] for c in commands)


def test_start_reports_unit_that_stops(updater: ServicesUpdater) -> None:
    """
    A unit that exits right after starting fails the start, with a pointer to its status.

    Args:
        updater: The updater fixture.

    Returns:
        None.
    """
    log = mock.Mock()
    with mock.patch.object(services, 'run_command', return_value=True), \
            mock.patch.object(services, 'unit_state', return_value=('enabled', 'failed')):
        assert not services.start_units(('stretch_tray.service',), log, user=True)
    assert 'systemctl --user status stretch_tray.service' in log.call_args.args[0]


def test_power_config_not_applied_with_old_firmware(updater: ServicesUpdater) -> None:
    """
    apply refuses the power configuration when the check found the power board firmware too old.

    Args:
        updater: The updater fixture.

    Returns:
        None.
    """
    updater._power_firmware_ok = False
    item = UpdateItem(key=services.KEY_POWER, name='Robot power configuration', status=STATUS_MISSING,
                      action='Install')
    log = mock.Mock()
    with mock.patch.object(services, 'run_command') as run:
        assert not updater.apply([item], log)
    run.assert_not_called()
    assert services.MIN_POWER_FIRMWARE in log.call_args.args[0]


def test_power_firmware_unreadable(updater: ServicesUpdater) -> None:
    """
    If the power board firmware can't be read, the check is incomplete rather than passing.

    Args:
        updater: The updater fixture.

    Returns:
        None.
    """
    result = services.CheckResult()
    with mock.patch('os.path.exists', return_value=True), \
            mock.patch('stretch4_install.updaters.firmware.installed_version', return_value=(None, 'busy')):
        item = updater._check_power_firmware(result)
    assert item.status == STATUS_INFO and not result.complete
