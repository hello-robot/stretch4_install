"""Unit tests for the stretch_update_* updaters that don't touch the system."""

import os
from unittest import mock

import pytest

from stretch4_install.paths import factory_os_dir
from stretch4_install.updaters import services
from stretch4_install.updaters.base import (
    EXIT_FAILED,
    EXIT_UP_TO_DATE,
    EXIT_UPDATES,
    STATUS_ERROR,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_OPTIONAL,
    CheckResult,
    UpdateItem,
    select_items,
)
from stretch4_install.updaters.ros_workspace import read_repos_file


@pytest.mark.parametrize('version, expected', [
    ('hello_pimu2_v0.1.38p13', (13, 0, 1, 38)),
    ('hello-pimu2.v0.1.38p13', (13, 0, 1, 38)),
    ('hello_pimu2.v0.2.0p12', (12, 0, 2, 0)),
    ('Unknown', None),
    ('', None),
])
def test_parse_firmware_version(version: str, expected: tuple | None) -> None:
    """
    Firmware versions parse regardless of how the device name is spelled.

    Args:
        version: The version string.
        expected: The parsed (protocol, major, minor, bugfix), or None.

    Returns:
        None.
    """
    assert services.parse_firmware_version(version) == expected


@pytest.mark.parametrize('installed, ok', [
    ('hello-pimu2.v0.1.38p13', True),    # Exactly the minimum
    ('hello-pimu2.v0.1.39p13', True),
    ('hello-pimu2.v0.2.0p13', True),
    ('hello-pimu2.v0.1.0p14', True),     # Newer protocol wins, as in FirmwareVersion
    ('hello-pimu2.v0.1.37p13', False),
    ('hello-pimu2.v0.9.9p12', False),    # Older protocol loses
])
def test_power_firmware_minimum(installed: str, ok: bool) -> None:
    """
    The power configuration is blocked below MIN_POWER_FIRMWARE and allowed at or above it.

    Args:
        installed: The power board's firmware version.
        ok: Whether it meets the minimum.

    Returns:
        None.
    """
    updater = services.ServicesUpdater()
    result = CheckResult()
    real_exists = os.path.exists
    with mock.patch('os.path.exists', side_effect=lambda p: p == '/dev/hello-power-periph' or real_exists(p)), \
            mock.patch('stretch4_install.updaters.firmware.installed_version', return_value=(installed, None)), \
            mock.patch('subprocess.run', return_value=mock.Mock(returncode=services.POWER_NOT_APPLIED,
                                                                stdout='not applied')):
        items = updater._check_power(result)

    firmware, power = items
    assert firmware.key == services.KEY_POWER_FIRMWARE
    assert (firmware.status != STATUS_ERROR) == ok
    if ok:
        assert power.status == STATUS_MISSING and power.action == 'Install'
    else:
        # Applying it is blocked, and reported as a problem
        assert power.status == STATUS_ERROR and not power.action
        assert not power.is_pending


def test_power_without_board_skips_firmware_check() -> None:
    """
    Without a power board, the power configuration is reported without a firmware item.

    Returns:
        None.
    """
    updater = services.ServicesUpdater()
    real_exists = os.path.exists
    with mock.patch('os.path.exists', side_effect=lambda p: p != '/dev/hello-power-periph' and real_exists(p)), \
            mock.patch('subprocess.run', return_value=mock.Mock(returncode=services.POWER_APPLIED,
                                                                stdout='applied (v5)')):
        items = updater._check_power(CheckResult())
    assert [i.key for i in items] == [services.KEY_POWER]
    assert items[0].status == STATUS_OK


def test_read_repos_file() -> None:
    """
    The shipped .repos file parses into folder name -> url and version.

    Returns:
        None.
    """
    repos = read_repos_file(str(factory_os_dir() / 'stretch_ros2_jazzy.repos'))
    assert repos['stretch4_ros2'] == {'type': 'git', 'url': 'https://github.com/hello-robot/stretch4_ros2',
                                      'version': 'jazzy'}
    assert 'HesaiLidar_ROS_2.0' in repos


def test_exit_codes_and_selection() -> None:
    """
    --check exit codes, and which items --auto_install and --only pick.

    Returns:
        None.
    """
    ok = UpdateItem(key='a', name='a', status=STATUS_OK)
    missing = UpdateItem(key='b', name='b', status=STATUS_MISSING, action='Install')
    optional = UpdateItem(key='c', name='c', status=STATUS_OPTIONAL, action='Install')
    error = UpdateItem(key='d', name='d', status=STATUS_ERROR)

    assert CheckResult([ok]).exit_code() == EXIT_UP_TO_DATE
    assert CheckResult([ok, missing, optional]).exit_code() == EXIT_UPDATES
    assert CheckResult([ok, missing, error]).exit_code() == EXIT_FAILED
    assert CheckResult([ok], complete=False).exit_code() == EXIT_FAILED

    result = CheckResult([ok, missing, optional, error])
    assert select_items(result, None) == [missing]
    assert select_items(result, ['c', 'a']) == [optional]   # Only items with an action
