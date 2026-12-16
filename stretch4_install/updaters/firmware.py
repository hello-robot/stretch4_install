"""
stretch_update_firmware: firmware of the robot's boards, flashed with REx_firmware_updater.

With --tag, the firmware is built from that release tag of ~/repos/stretch_firmware_ii
and flashed by firmware_source.py. stretch_firmware_ii is private, so robots without a
clone of it ignore the tag and check the latest release binaries instead.

Before flashing with --tag, the version each board had is recorded (see tag_undo.py);
--undo_tag flashes the release binary of that version again.
"""

from __future__ import annotations

import contextlib
import glob
import io
import logging
import os
import re
import shutil
import sys
from typing import Any

from stretch4_install.paths import home_path
from stretch4_install.releases import FIRMWARE_REPO, remote_tag_sha
from stretch4_install.updaters import gitutil, tag_undo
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

# Board -> sketch in stretch_firmware_ii/arduino, as compile_and_upload.py names them
SKETCHES = {
    'hello-power-periph': 'hello_pimu2',
    'hello-motor-lift': 'hello_stepper2',
    'hello-motor-arm': 'hello_stepper2',
    'hello-motor-omni-0': 'hello_stepper2',
    'hello-motor-omni-1': 'hello_stepper2',
    'hello-motor-omni-2': 'hello_stepper2',
    'hello-esp32': 'hello_esp',
    'hello-pixart-j3': 'hello_pixart_j3',
}

VERSION_RE = re.compile(r'^#define\s+FIRMWARE_VERSION_HR\s+"([^"]+)"', re.M)

BODY_MISSING = ('hello-robot-stretch4-body is not installed, so firmware cannot be checked. '
                'Install it with stretch_update_python_packages.')

LOWER_LIFT = ('Before you continue, manually lower the lift all the way down and stow the wrist: '
              'the joints are not held in place while firmware is flashed.')

# Fetching a release tag of stretch_firmware_ii
FETCH_TIMEOUT_S = 120.0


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


def sketch_version(device: str, text: str) -> str:
    """
    Spell a firmware version as the release binaries are named, so versions compare as text.

    Args:
        device: The board.
        text: Text holding its version, e.g. 'hello-pimu2.v0.1.39p13'.

    Returns:
        The version named after the board's sketch, e.g. 'hello_pimu2.v0.1.39p13', or '' if
        the text has no version.
    """
    from stretch4_install.updaters.services import parse_firmware_version
    parsed = parse_firmware_version(text)
    if parsed is None:
        return ''
    protocol, major, minor, bugfix = parsed
    return f'{SKETCHES[device]}.v{major}.{minor}.{bugfix}p{protocol}'


def robot_hardware_present() -> bool:
    """
    Whether this computer is connected to robot boards.

    Returns:
        True if any /dev/hello-* device exists.
    """
    return bool(glob.glob('/dev/hello-*'))


def firmware_repo_dir() -> str:
    """
    Where a clone of stretch_firmware_ii is looked for.

    Returns:
        The path of ~/repos/stretch_firmware_ii.
    """
    return home_path('repos', FIRMWARE_REPO)


def source_firmware_version(repo: str, ref: str, sketch: str) -> str | None:
    """
    Read the firmware version a sketch builds at a given commit of stretch_firmware_ii.

    Args:
        repo: Path of the stretch_firmware_ii clone.
        ref: A tag, branch or commit in it.
        sketch: The sketch, e.g. 'hello_pimu2'.

    Returns:
        The FIRMWARE_VERSION_HR string from the sketch's Common.h (e.g.
        'hello-pimu2.v0.1.13p13'), or None if it can't be read.
    """
    ok, text = gitutil.git(repo, 'show', f'{ref}:arduino/{sketch}/Common.h')
    m = VERSION_RE.search(text) if ok else None
    return m.group(1) if m else None


class FirmwareUpdater(Updater):
    """Compares the robot's board firmware with the recommended releases and flashes updates."""

    name = 'firmware'
    command = 'stretch_update_firmware'
    title = 'Firmware'
    can_undo_tag = True
    description = ('Check the firmware of every board in the robot against the recommended release, and flash '
                   'the boards that need it with REx_firmware_updater. Checking does not stop the '
                   'stretch_body_server; flashing does.')

    def __init__(self) -> None:
        """
        Initialize the updater.

        Returns:
            None.
        """
        super().__init__()
        # The stretch_firmware_ii clone the latest check found for self.tag, or None to
        # flash the release binaries
        self._repo: str | None = None

    def check(self) -> CheckResult:
        """
        Read the installed firmware and the recommended release for every board.

        With a tag and a clone of stretch_firmware_ii in ~/repos, compares each board with
        the firmware that tag builds instead (see _check_tag()). Without the clone, the
        tag is ignored, with a warning. With undo_tag, compares the boards a release was
        flashed to with the firmware they had before (see _check_undo()).

        Returns:
            The check result.
        """
        result = CheckResult()
        self._repo = None
        if self.undo_tag and not tag_undo.firmware_records():
            return result
        if self.tag:
            repo = firmware_repo_dir()
            if gitutil.git(repo, 'rev-parse', '--git-dir')[0]:
                self._repo = repo
            else:
                result.warnings.append(f'{FIRMWARE_REPO} is not cloned in ~/repos, so the tag {self.tag} is ignored '
                                       'for firmware: checking the latest release binaries instead.')
        if not robot_hardware_present():
            result.warnings.append('No robot boards found (/dev/hello-*), so firmware was not checked.')
            result.complete = False
            return result

        installed, err = read_installed()
        if installed is None:
            result.warnings.append(err)
            result.complete = False
            return result
        if self.undo_tag:
            return self._check_undo(installed, result)
        if self._repo:
            return self._check_tag(installed, result)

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

    def _check_tag(self, installed: Any, result: CheckResult) -> CheckResult:
        """
        Compare each board with the firmware release tag self.tag builds in self._repo.

        A board already at the version the tag builds is not flashed again. When the clone
        doesn't have the tag, its commit is fetched to read the versions from, without
        creating the tag or touching the checkout.

        Args:
            installed: stretch4_body's FirmwareInstalled table of the boards.
            result: The result so far, holding any warnings.

        Returns:
            The check result.
        """
        from stretch4_install.updaters.services import parse_firmware_version

        ref = f'refs/tags/{self.tag}'
        have_tag, _ = gitutil.git(self._repo, 'rev-parse', '--verify', '--quiet', f'{ref}^{{commit}}')
        if not have_tag:
            _, origin = gitutil.git(self._repo, 'remote', 'get-url', 'origin')
            reachable, sha = remote_tag_sha(origin or 'origin', self.tag)
            if not reachable:
                result.warnings.append(f'Could not reach the remote of ~/repos/{FIRMWARE_REPO} to find {self.tag}.')
                result.complete = False
                return result
            if not sha:
                result.warnings.append(f'{FIRMWARE_REPO} has no tag {self.tag}.')
                result.complete = False
                return result
            fetched, _ = gitutil.git(self._repo, 'fetch', '--no-tags', '--no-write-fetch-head',
                                     '--no-recurse-submodules', 'origin', ref, timeout=FETCH_TIMEOUT_S)
            if not fetched:
                result.warnings.append(f'Could not fetch {self.tag} into ~/repos/{FIRMWARE_REPO} to read its '
                                       'firmware versions.')
                result.complete = False
                return result
            ref = sha

        for device, (label, _) in DEVICES.items():
            item = UpdateItem(key=device, name=label, status=STATUS_UPDATE, needs_terminal=True, action='Flash',
                              available=self.tag)
            if not installed.is_device_valid(device):
                item.status, item.action, item.available = STATUS_ERROR, '', ''
                item.detail = 'not found or not responding'
                result.items.append(item)
                continue
            if installed.is_version_known(device):
                item.installed = installed.config_info[device]['board_info']['firmware_version']
            else:
                item.installed = 'unknown'
            target = source_firmware_version(self._repo, ref, SKETCHES[device])
            if target is None:
                item.status, item.action = STATUS_ERROR, ''
                item.detail = f'could not read the firmware version of {SKETCHES[device]} at {self.tag}'
                result.items.append(item)
                continue
            item.available = f'{target} ({self.tag})'
            current = parse_firmware_version(item.installed)
            if current is None:
                item.detail = "this board's version can't be read to compare, so it is flashed to be sure"
            elif current == parse_firmware_version(target):
                item.status, item.action = STATUS_OK, ''
            result.items.append(item)
        return result

    def _check_undo(self, installed: Any, result: CheckResult) -> CheckResult:
        """
        Compare each board a release was flashed to with the firmware it had before.

        Only a board still at the release's firmware is flashed, and only with a version that
        has a release binary and that the installed stretch4_body can talk to: otherwise it
        could not be verified, nor a stepper get its calibration back.

        Args:
            installed: stretch4_body's FirmwareInstalled table of the boards.
            result: The result so far, holding any warnings.

        Returns:
            The check result.
        """
        records = tag_undo.firmware_records()
        published: dict[str, set[str]] = {}
        try:
            from stretch4_body.core.factory.firmware_available import FirmwareAvailable
            with _quiet():
                versions = FirmwareAvailable(use_devices()).versions
            published = {d: {sketch_version(d, str(v)) for v in vs} for d, vs in versions.items()}
        except Exception as e:
            result.warnings.append(f"Couldn't look up the firmware release binaries: {e}")
        # FirmwareAvailable doesn't raise when GitHub can't be reached: it finds nothing
        reachable = any(published.values())

        for device, (label, _) in DEVICES.items():
            if device not in records:
                continue
            record = records[device]
            before = record['version']
            item = UpdateItem(key=device, name=label, status=STATUS_INFO, needs_terminal=True)
            result.items.append(item)
            if not installed.is_device_valid(device):
                item.status, item.detail = STATUS_ERROR, 'not found or not responding'
                continue
            known = installed.is_version_known(device)
            item.installed = installed.config_info[device]['board_info']['firmware_version'] if known else 'unknown'
            current = sketch_version(device, item.installed)
            if not before:
                item.detail = (f"its version before {record['tag']} couldn't be read, so it is not known what to "
                               'flash: left as it is')
                continue
            if current == before:
                item.status = STATUS_OK
                continue
            if current not in record['flashed']:
                item.detail = f'no longer at the firmware of {record["tag"]}: left as it is'
                continue
            item.available = before
            protocol = before[before.rindex('p'):]
            if not reachable:
                item.status = STATUS_ERROR
                item.detail = 'could not look up its release binary on GitHub'
                result.complete = False
            elif before not in published.get(device, set()):
                item.status = STATUS_ERROR
                item.detail = 'has no release binary (development firmware?): flash it from source'
            elif not installed.is_protocol_supported(device, protocol):
                item.status = STATUS_ERROR
                item.detail = (f"protocol {protocol} is not supported by this stretch4_body: return that first "
                               'with stretch_update_python_packages --undo_tag, and restart the stretch_body_server')
            else:
                item.status, item.action = STATUS_UPDATE, 'Flash'
                item.detail = f'flash the version it had before {record["tag"]}'
        return result

    def install_notes(self, items: list[UpdateItem]) -> list[str]:
        """
        Ask for the robot to be put in a safe pose, and warn that flashing stops the robot
        server and must not be interrupted.

        Args:
            items: The boards about to be flashed.

        Returns:
            Lines to show before the confirmation prompt.
        """
        notes = [LOWER_LIFT,
                 'Flashing stops the stretch_body_server, and starts it again afterwards.',
                 'Keep the robot powered on and do not unplug it until flashing finishes.']
        if self._repo:
            where = self._repo.replace(os.path.expanduser('~'), '~', 1)
            notes.insert(1, f'The firmware is built from {where} at {self.tag} with compile_and_upload.py '
                            '(the checkout is restored afterwards).')
        return notes

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Flash the given boards with REx_firmware_updater, or from the release tag's source.

        With a tag, the version each board has is recorded first, for --undo_tag. With
        undo_tag, the release binary of that version is flashed instead.

        Args:
            items: The boards to flash.
            log: Called with progress output.

        Returns:
            True if every board flashed and verified.
        """
        if self.undo_tag:
            ok = run_command([sys.executable, '-m', 'stretch4_install.updaters.firmware_source', '--binaries',
                              *[f'{i.key}={i.available}' for i in items]], log, interactive=True)
        else:
            if self.tag:
                # Before flashing: flashing the ESP32 powers off the robot
                for i in items:
                    tag_undo.record_firmware(i.key, sketch_version(i.key, i.installed),
                                             sketch_version(i.key, i.available), self.tag, log)
            ok = self._flash(items, log)
        if ok and not self.tag:
            # At the firmware from before the release, or the latest: there is nothing left to undo
            for i in items:
                tag_undo.forget_firmware(i.key)
        return ok

    def _flash(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Flash the given boards from the release tag's source when there is a clone of it, else
        with REx_firmware_updater.

        Args:
            items: The boards to flash.
            log: Called with progress output.

        Returns:
            True if every board flashed and verified.
        """
        if self._repo:
            # Its own process, as REx_firmware_updater is: it stops and restarts the server itself
            return run_command([sys.executable, '-m', 'stretch4_install.updaters.firmware_source',
                                '--repo', self._repo, '--tag', self.tag, *[i.key for i in items]],
                               log, interactive=True)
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
