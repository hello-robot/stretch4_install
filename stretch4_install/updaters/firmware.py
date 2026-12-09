"""stretch_update_firmware: firmware of the robot's boards, flashed with REx_firmware_updater."""

from __future__ import annotations

import contextlib
import glob
import io
import logging
import shutil

from stretch4_install.updaters.base import (
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_OK,
    STATUS_UPDATE,
    CheckResult,
    Log,
    UpdateItem,
    Updater,
    run_command,
)

# Board -> (label, REx_firmware_updater flag)
DEVICES = {
    'hello-power-periph': ('Power board (pimu2)', '--pimu'),
    'hello-motor-lift': ('Lift stepper', '--lift'),
    'hello-motor-arm': ('Arm stepper', '--arm'),
    'hello-motor-omni-0': ('Omni wheel 0 stepper', '--wheel_0'),
    'hello-motor-omni-1': ('Omni wheel 1 stepper', '--wheel_1'),
    'hello-motor-omni-2': ('Omni wheel 2 stepper', '--wheel_2'),
    'hello-esp32': ('ESP32', '--esp32'),
    'hello-pixart-j3': ('PixArt J3 (line sensor)', '--pixart'),
}

BODY_MISSING = ('hello-robot-stretch4-body is not installed, so firmware cannot be checked. '
                'Install it with stretch_update_python_packages.')


def use_devices(devices: list[str] | None = None) -> dict[str, bool]:
    """
    Build the use_device map the stretch4_body firmware tools expect.

    Args:
        devices: Boards to include, or None for all of them.

    Returns:
        A mapping from every known board to whether it is included.
    """
    return {d: devices is None or d in devices for d in DEVICES}


@contextlib.contextmanager
def _quiet():
    """
    Silence the prints and log records of the stretch4_body firmware tools.

    Returns:
        A context manager.
    """
    logging.disable(logging.CRITICAL)
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield
    finally:
        logging.disable(logging.NOTSET)


def read_installed(devices: list[str] | None = None):
    """
    Read the installed firmware without stopping a running stretch_body_server.

    Args:
        devices: Boards to read, or None for all of them.

    Returns:
        A tuple of (FirmwareInstalled or None, error message or None).
    """
    use_device = use_devices(devices)
    try:
        from stretch4_body.core.factory import firmware_installed
    except ImportError:
        return None, BODY_MISSING
    reader = getattr(firmware_installed, 'read_installed_firmware', None)
    try:
        with _quiet():
            if reader is not None:
                installed, _ = reader(use_device)
                return installed, None
            # stretch4_body before the firmware_info query: only possible with the server stopped
            from stretch4_body.utils.server_power import is_server_running
            if is_server_running():
                return None, ('This hello-robot-stretch4-body cannot read firmware while stretch_body_server runs. '
                              'Update it with stretch_update_python_packages.')
            return firmware_installed.FirmwareInstalled(use_device), None
    except RuntimeError as e:
        return None, str(e)
    except Exception as e:
        return None, f'Could not read the installed firmware: {e}'


def installed_version(device: str) -> tuple[str | None, str | None]:
    """
    Read one board's installed firmware version string.

    Args:
        device: The board, e.g. 'hello-power-periph'.

    Returns:
        A tuple of (version string or None, error message or None). Both are None when
        the board was read but did not report a version.
    """
    installed, err = read_installed([device])
    if installed is None:
        return None, err
    if not installed.is_device_valid(device):
        return None, f'{DEVICES[device][0]} not found or not responding'
    if not installed.is_version_known(device):
        return None, None
    return installed.config_info[device]['board_info']['firmware_version'], None


def robot_hardware_present() -> bool:
    """
    Whether this computer is connected to robot boards.

    Returns:
        True if any /dev/hello-* device exists.
    """
    return bool(glob.glob('/dev/hello-*'))


class FirmwareUpdater(Updater):
    """Compares the robot's board firmware with the recommended releases and flashes updates."""

    name = 'firmware'
    command = 'stretch_update_firmware'
    title = 'Firmware'
    description = ('Check the firmware of every board in the robot against the recommended release, and flash '
                   'the boards that need it with REx_firmware_updater. Checking does not stop the '
                   'stretch_body_server; flashing does.')

    def check(self) -> CheckResult:
        """
        Read the installed firmware and the recommended release for every board.

        Returns:
            The check result.
        """
        result = CheckResult()
        if not robot_hardware_present():
            result.warnings.append('No robot boards found (/dev/hello-*), so firmware was not checked.')
            result.complete = False
            return result

        installed, err = read_installed()
        if installed is None:
            result.warnings.append(err)
            result.complete = False
            return result

        recommended = None
        try:
            from stretch4_body.core.factory.firmware_recommended import FirmwareRecommended
            with _quiet():
                recommended = FirmwareRecommended(use_devices(), installed=installed).recommended
        except Exception as e:
            result.warnings.append(f"Couldn't fetch the available firmware releases ({e}): "
                                   'check the internet connection.')
            result.complete = False

        for device, (label, _) in DEVICES.items():
            item = UpdateItem(key=device, name=label, status=STATUS_OK, needs_terminal=True)
            if not installed.is_device_valid(device):
                item.status = STATUS_ERROR
                item.detail = 'not found or not responding'
                result.items.append(item)
                continue

            rec = recommended.get(device) if recommended else None
            if not installed.is_version_known(device):
                item.installed = 'unknown'
                if device == 'hello-esp32' and rec is not None:
                    # ESP32 firmware before hello-esp.v0.2.0p1 has no RPC to report its version
                    item.status = STATUS_UPDATE
                    item.available = str(rec)
                    item.action = 'Flash'
                    item.detail = 'firmware too old to report its version'
                else:
                    item.status = STATUS_INFO
                    item.detail = 'version cannot be read from this board'
                result.items.append(item)
                continue

            version = installed.get_version(device)
            item.installed = installed.config_info[device]['board_info']['firmware_version']
            protocol_ok = installed.config_info[device].get('installed_protocol_valid', True)
            if rec is not None and rec > version:
                item.status = STATUS_UPDATE
                item.available = str(rec)
                item.action = 'Flash'
            elif rec is not None and rec < version:
                item.detail = f'newer than the recommended {rec}'
            elif rec is None and recommended is not None:
                item.status = STATUS_INFO
                item.detail = 'no recommended release (development firmware?)'
            if not protocol_ok:
                item.status = STATUS_ERROR if not item.action else STATUS_UPDATE
                item.detail = (f'protocol {installed.config_info[device]["board_info"].get("protocol_version")} '
                               'is not supported by the installed stretch4_body')
            result.items.append(item)
        return result

    def install_notes(self, items: list[UpdateItem]) -> list[str]:
        """
        Warn that flashing stops the robot server and must not be interrupted.

        Args:
            items: The boards about to be flashed.

        Returns:
            Lines to show before the confirmation prompt.
        """
        return ['Flashing stops the stretch_body_server, and starts it again afterwards.',
                'Keep the robot powered on and do not unplug it until flashing finishes.']

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Flash the given boards with REx_firmware_updater.

        Args:
            items: The boards to flash.
            log: Called with progress output.

        Returns:
            True if every board flashed and verified.
        """
        tool = shutil.which('REx_firmware_updater')
        if tool is None:
            log(BODY_MISSING)
            return False
        flags = [DEVICES[i.key][1] for i in items]
        # REx_firmware_updater stops and restarts the server itself; it prompts for sudo
        return run_command([tool, '--install', '--no_prompts', *flags], log, interactive=True)


def main() -> int:
    """
    Entry point of stretch_update_firmware.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.base import run_cli
    return run_cli(FirmwareUpdater())
