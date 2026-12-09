"""Tests of stretch_update_services' zenoh, user service and power checks, with systemd replaced by fakes."""

from pathlib import Path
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


def check_zenoh(updater: ServicesUpdater, tmp_path: Path, unit: str | None, enabled: str = 'enabled'):
    """
    Run the zenoh router check against a fake installed unit file.

    Args:
        updater: The updater.
        tmp_path: Folder for the fake unit file.
        unit: The installed unit file's content, or None if it isn't installed.
        enabled: What systemctl is-enabled reports.

    Returns:
        The zenoh item.
    """
    path = tmp_path / 'zenoh.service'
    if unit is not None:
        path.write_text(unit)
    with mock.patch.object(services, 'ZENOH_UNIT_PATH', str(path)), \
            mock.patch.object(services, 'unit_state', return_value=(enabled, 'active')):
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


@pytest.mark.parametrize('state, tool, status', [
    (('enabled', 'active'), True, STATUS_OK),
    (('enabled', 'failed'), True, STATUS_INFO),
    (('not-found', 'inactive'), True, STATUS_MISSING),
    (('not-found', 'inactive'), False, STATUS_ERROR),
])
def test_user_service(updater: ServicesUpdater, state: tuple[str, str], tool: bool, status: str) -> None:
    """
    A user service is installed when missing, and is a problem when the tool that installs it is missing.

    Args:
        updater: The updater fixture.
        state: What systemctl --user reports (is-enabled, is-active).
        tool: Whether the installing command is on PATH.
        status: The expected item status.

    Returns:
        None.
    """
    with mock.patch.object(services, 'unit_state', return_value=state), \
            mock.patch('shutil.which', return_value='/usr/bin/tool' if tool else None):
        item = updater._check_user_service(services.KEY_TRAY, 'Stretch tray', 'stretch_tray.service', 'stretch_tray')
    assert item.status == status
    assert bool(item.action) == (status == STATUS_MISSING)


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
