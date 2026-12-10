"""Tests of stretch_update_firmware, with the stretch4_body firmware tools replaced by fakes."""

import functools
import sys
import types
from unittest import mock

import pytest

from stretch4_install.updaters import firmware
from stretch4_install.updaters.base import (
    EXIT_FAILED,
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_OK,
    STATUS_UPDATE,
    UpdateItem,
)
from stretch4_install.updaters.firmware import DEVICES, FirmwareUpdater
from stretch4_install.updaters.services import parse_firmware_version


@functools.total_ordering
class FakeVersion:
    """A firmware version that compares like stretch4_body's FirmwareVersion."""

    def __init__(self, text: str) -> None:
        """
        Initialize the version.

        Args:
            text: The version string, e.g. 'hello-motor.v0.1.0p1'.

        Returns:
            None.
        """
        self.text = text
        self.key = parse_firmware_version(text)

    def __eq__(self, other: object) -> bool:
        """
        Compare two versions for equality.

        Args:
            other: The other version.

        Returns:
            True if both have the same protocol and version numbers.
        """
        return isinstance(other, FakeVersion) and self.key == other.key

    def __lt__(self, other: 'FakeVersion') -> bool:
        """
        Compare two versions.

        Args:
            other: The other version.

        Returns:
            True if this version is older.
        """
        return self.key < other.key

    def __str__(self) -> str:
        """
        Render the version.

        Returns:
            The version string.
        """
        return self.text


class FakeInstalled:
    """Stands in for stretch4_body's FirmwareInstalled."""

    def __init__(self, boards: dict[str, str | None], bad_protocol: tuple[str, ...] = ()) -> None:
        """
        Initialize the installed firmware table.

        Args:
            boards: Installed version per responding board; None when the board can't report it.
                Boards left out are not found.
            bad_protocol: Boards whose protocol the installed stretch4_body doesn't support.

        Returns:
            None.
        """
        self.boards = boards
        self.config_info = {d: {'board_info': {'firmware_version': v, 'protocol_version': 'p0'},
                                'installed_protocol_valid': d not in bad_protocol} for d, v in boards.items()}

    def is_device_valid(self, device: str) -> bool:
        """
        Whether a board responded.

        Args:
            device: The board.

        Returns:
            True if it responded.
        """
        return device in self.boards

    def is_version_known(self, device: str) -> bool:
        """
        Whether a board reported its version.

        Args:
            device: The board.

        Returns:
            True if it did.
        """
        return self.boards.get(device) is not None

    def get_version(self, device: str) -> FakeVersion:
        """
        A board's installed version.

        Args:
            device: The board.

        Returns:
            The comparable version.
        """
        return FakeVersion(self.boards[device])


def fake_recommended(recommended: dict[str, str] | None) -> dict[str, types.ModuleType]:
    """
    Build fake stretch4_body modules whose FirmwareRecommended recommends the given versions.

    Args:
        recommended: Recommended version per board, or None to make fetching the releases fail.

    Returns:
        Entries to patch into sys.modules.
    """
    def factory(use_device: dict, installed: object) -> types.SimpleNamespace:
        if recommended is None:
            raise ConnectionError('offline')
        return types.SimpleNamespace(recommended={d: FakeVersion(v) for d, v in recommended.items()})

    module = types.ModuleType('firmware_recommended')
    module.FirmwareRecommended = factory
    return {'stretch4_body': types.ModuleType('stretch4_body'),
            'stretch4_body.core': types.ModuleType('stretch4_body.core'),
            'stretch4_body.core.factory': types.ModuleType('stretch4_body.core.factory'),
            'stretch4_body.core.factory.firmware_recommended': module}


def run_check(installed: FakeInstalled | None, recommended: dict[str, str] | None, hardware: bool = True,
              read_error: str | None = None):
    """
    Run the firmware check against fake boards.

    Args:
        installed: The installed firmware, or None when it couldn't be read.
        recommended: Recommended versions, or None when fetching them fails.
        hardware: Whether /dev/hello-* devices exist.
        read_error: The error reading the installed firmware returns.

    Returns:
        The check result.
    """
    with mock.patch.object(firmware, 'robot_hardware_present', return_value=hardware), \
            mock.patch.object(firmware, 'read_installed', return_value=(installed, read_error)), \
            mock.patch.dict(sys.modules, fake_recommended(recommended)):
        return FirmwareUpdater().check()


def test_no_robot_boards() -> None:
    """
    Without /dev/hello-* devices (e.g. a laptop), the check is incomplete and lists nothing.

    Returns:
        None.
    """
    result = run_check(None, {}, hardware=False)
    assert not result.items and result.exit_code() == EXIT_FAILED


def test_unreadable_firmware() -> None:
    """
    When the installed firmware can't be read, the reason is reported as a warning.

    Returns:
        None.
    """
    result = run_check(None, {}, read_error='server too old')
    assert result.warnings == ['server too old'] and result.exit_code() == EXIT_FAILED


def test_check_classifies_boards() -> None:
    """
    Each board is ok, an update, informational or a problem depending on what it reports.

    Returns:
        None.
    """
    installed = FakeInstalled({
        'hello-motor-lift': 'hello-motor.v0.1.0p1',     # Older than recommended
        'hello-motor-arm': 'hello-motor.v0.2.0p1',      # Recommended
        'hello-motor-omni-0': 'hello-motor.v0.3.0p1',   # Newer than recommended
        'hello-motor-omni-1': 'hello-motor.v0.2.0p1',   # Protocol not supported by stretch4_body
        'hello-motor-omni-2': 'hello-motor.v0.2.0p1',   # No recommended release
        'hello-esp32': None,                            # Too old to report its version
        'hello-pixart-j3': None,                        # Never reports a version
    }, bad_protocol=('hello-motor-omni-1',))            # hello-power-periph is not found
    recommended = {d: 'hello-motor.v0.2.0p1' for d in ('hello-motor-lift', 'hello-motor-arm',
                                                        'hello-motor-omni-0', 'hello-motor-omni-1')}
    recommended['hello-esp32'] = 'hello-esp.v0.2.6p1'
    result = run_check(installed, recommended)
    items = {i.key: i for i in result.items}

    assert list(items) == list(DEVICES)
    assert (items['hello-motor-lift'].status, items['hello-motor-lift'].action) == (STATUS_UPDATE, 'Flash')
    assert items['hello-motor-lift'].available == 'hello-motor.v0.2.0p1'
    assert items['hello-motor-arm'].status == STATUS_OK
    assert items['hello-motor-omni-0'].status == STATUS_OK and 'newer' in items['hello-motor-omni-0'].detail
    assert items['hello-motor-omni-1'].status == STATUS_ERROR
    assert items['hello-motor-omni-2'].status == STATUS_INFO
    assert (items['hello-esp32'].status, items['hello-esp32'].action) == (STATUS_UPDATE, 'Flash')
    assert items['hello-pixart-j3'].status == STATUS_INFO
    assert items['hello-power-periph'].status == STATUS_ERROR
    assert all(i.needs_terminal for i in result.items)


def test_offline_check_is_incomplete() -> None:
    """
    When the firmware releases can't be fetched, installed versions are listed and the check is incomplete.

    Returns:
        None.
    """
    result = run_check(FakeInstalled({d: 'hello-motor.v0.2.0p1' for d in DEVICES}), None)
    assert not result.complete and result.warnings
    assert result.exit_code() == EXIT_FAILED


def test_apply_flashes_selected_boards() -> None:
    """
    Flashing runs REx_firmware_updater once with a flag per board, in a terminal.

    Returns:
        None.
    """
    items = [UpdateItem(key=d, name=d, status=STATUS_UPDATE, action='Flash')
             for d in ('hello-motor-lift', 'hello-power-periph')]
    with mock.patch('shutil.which', return_value='/usr/bin/REx_firmware_updater'), \
            mock.patch.object(firmware, 'run_command', return_value=True) as run:
        assert FirmwareUpdater().apply(items, print)
    assert run.call_args.args[0] == ['/usr/bin/REx_firmware_updater', '--install', '--no_prompts',
                                     '--lift', '--pimu']
    assert run.call_args.kwargs['interactive']


def test_apply_without_stretch4_body() -> None:
    """
    Without REx_firmware_updater, apply fails and says to install the Python packages.

    Returns:
        None.
    """
    log = mock.Mock()
    with mock.patch('shutil.which', return_value=None), mock.patch.object(firmware, 'run_command') as run:
        assert not FirmwareUpdater().apply([UpdateItem(key='hello-esp32', name='ESP32', status=STATUS_UPDATE)], log)
    run.assert_not_called()
    log.assert_called_with(firmware.BODY_MISSING)


def test_read_installed_without_stretch4_body() -> None:
    """
    read_installed reports that stretch4_body is missing instead of raising.

    Returns:
        None.
    """
    with mock.patch.dict(sys.modules, {'stretch4_body': None}):
        assert firmware.read_installed() == (None, firmware.BODY_MISSING)


def test_read_installed_passes_server_errors_through() -> None:
    """
    An error from stretch4_body's server query (e.g. the server is too old) is returned, not raised.

    Returns:
        None.
    """
    module = types.ModuleType('firmware_installed')
    module.read_installed_firmware = mock.Mock(side_effect=RuntimeError('server does not support it'))
    modules = {'stretch4_body': types.ModuleType('stretch4_body'),
               'stretch4_body.core': types.ModuleType('stretch4_body.core'),
               'stretch4_body.core.factory': types.SimpleNamespace(firmware_installed=module)}
    with mock.patch.dict(sys.modules, modules):
        assert firmware.read_installed() == (None, 'server does not support it')
    assert module.read_installed_firmware.call_args.args[0] == {d: True for d in DEVICES}


def test_devices_match_stretch4_body() -> None:
    """
    Every board stretch4_body reads firmware from (its robot params) has a REx_firmware_updater flag here.

    Skipped when stretch4_body or the robot's params aren't available.

    Returns:
        None.
    """
    installed = pytest.importorskip('stretch4_body.core.factory.firmware_installed')
    if not hasattr(installed, 'device_names'):
        pytest.skip('this stretch4_body has no device_names()')
    try:
        names = installed.device_names()
    except Exception as e:
        pytest.skip(f'robot params unavailable: {e}')
    assert set(names) <= set(DEVICES)
