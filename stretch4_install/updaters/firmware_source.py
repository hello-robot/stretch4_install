"""
Flash board firmware built from a release tag of a stretch_firmware_ii clone.

stretch_update_firmware --tag runs this in its own process:

    python3 -m stretch4_install.updaters.firmware_source --repo ~/repos/stretch_firmware_ii --tag TAG DEVICE...

Each board is built and uploaded with the clone's compile_and_upload.py, then put through
the checks REx_firmware_updater runs after every flash: the board returns to the bus,
answers, and reports the tag's firmware version, and a stepper gets its gains, encoder
calibration and stepper type written back to flash. The stretch_body_server is stopped
while flashing and started again afterwards, and the clone is returned to the branch or
commit it was on.

The power board (pimu2) is flashed last, as REx_firmware_updater does: while it reboots,
the other boards drop off USB for a moment. Before each board is flashed, its /dev/hello-*
port is waited for.

stretch_update_firmware --undo_tag flashes release binaries of given versions instead, with
the same checks. REx_firmware_updater can't be used for it: --install_version asks which
version to flash.

    python3 -m stretch4_install.updaters.firmware_source --binaries DEVICE=VERSION...
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

from stretch4_install.updaters import gitutil
from stretch4_install.updaters.firmware import BODY_MISSING, DEVICES, SKETCHES, source_firmware_version

STEPPER_SKETCH = 'hello_stepper2'

# Flashing the power board drops the other boards off USB while it reboots, so it goes last
POWER_BOARD = 'hello-power-periph'
FLASH_ORDER = [d for d in DEVICES if d != POWER_BOARD] + [POWER_BOARD]

# How long a board's /dev/hello-* port may take to appear before it is flashed
PORT_TIMEOUT_S = 30.0


def checkout_tag(repo: str, tag: str) -> str | None:
    """
    Check out a tag in the clone, fetching it first if the clone doesn't have it.

    Args:
        repo: Path of the stretch_firmware_ii clone.
        tag: The release tag.

    Returns:
        The branch (or commit, if detached) the clone was on, to restore afterwards, or
        None if the tag could not be checked out. A clone with uncommitted changes is
        left alone.
    """
    ok, porcelain = gitutil.git(repo, 'status', '--porcelain', '--untracked-files=no')
    if not ok or porcelain:
        print(f'{repo} has uncommitted changes, so {tag} was not checked out.')
        return None
    _, branch = gitutil.git(repo, 'rev-parse', '--abbrev-ref', 'HEAD')
    _, sha = gitutil.git(repo, 'rev-parse', 'HEAD')
    original = sha if branch == 'HEAD' else branch
    have_tag, _ = gitutil.git(repo, 'rev-parse', '--verify', '--quiet', f'refs/tags/{tag}^{{commit}}')
    if not have_tag and subprocess.call(['git', '-C', repo, 'fetch', 'origin', 'tag', tag, '--no-tags'],
                                        env=gitutil.GIT_ENV) != 0:
        print(f'Could not fetch {tag} into {repo}.')
        return None
    if subprocess.call(['git', '-C', repo, '-c', 'advice.detachedHead=false', 'checkout', tag]) != 0:
        print(f'Could not check out {tag} in {repo}.')
        return None
    return original


def restore_checkout(repo: str, original: str) -> None:
    """
    Return the clone to the branch or commit it was on.

    Args:
        repo: Path of the stretch_firmware_ii clone.
        original: What checkout_tag() returned.

    Returns:
        None.
    """
    if subprocess.call(['git', '-C', repo, '-c', 'advice.detachedHead=false', 'checkout', original]) != 0:
        print(f'Could not check {original} out again in {repo}; it is still at the release tag.')


def post_flash_steps(targets: dict[str, Any]) -> Any:
    """
    Get stretch4_body's per-board post-flash steps.

    FirmwareUpdater's constructor reads the release binaries from GitHub and plans an
    update; only its per-board steps are needed here, so it is created without running
    the constructor, with the attributes those steps read.

    Args:
        targets: Mapping from board to the FirmwareVersion it should report after flashing.

    Returns:
        A FirmwareUpdater whose wait_on_return_to_bus, verify_establish_comms,
        verify_firmware_version, extract_stepper_type and flash_stepper_calibration work.
    """
    from stretch4_body.core.factory.firmware_updater import FirmwareUpdater

    steps = FirmwareUpdater.__new__(FirmwareUpdater)
    steps.args = argparse.Namespace(dummy=False)
    steps.state = {'dummy': False}
    steps.target = targets
    steps.stepper_type = None
    return steps


def port_present(device: str) -> bool:
    """
    Whether a board's serial port is on the bus.

    Args:
        device: The board, e.g. 'hello-motor-arm'.

    Returns:
        True if /dev/<device> exists.
    """
    return os.path.exists(f'/dev/{device}')


def wait_for_port(device: str, timeout: float = PORT_TIMEOUT_S) -> bool:
    """
    Wait for a board's serial port to appear, e.g. after another board's flash dropped it off USB.

    Args:
        device: The board.
        timeout: How long to wait, in seconds.

    Returns:
        True if /dev/<device> exists within the timeout; otherwise the reason is printed.
    """
    if port_present(device):
        return True
    print(f'Waiting up to {timeout:.0f} s for /dev/{device} to appear...')
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.5)
        if port_present(device):
            return True
    print(f'/dev/{device} did not appear within {timeout:.0f} s, so {device} was not flashed.')
    return False


def release_transport_locks() -> None:
    """
    Release the transport locks this process holds on the boards, for the server to open them.

    stretch4_body takes a board's lock before opening its port, and releases it only when a
    board that opened is stopped: a board whose port was missing (e.g. a stepper read while
    off USB) keeps its lock until this process exits.

    Returns:
        None.
    """
    try:
        from stretch4_body.core import hello_utils
        free = getattr(hello_utils, 'free_transport_filelock', None)
        if free is None:
            return
        for device in DEVICES:
            free(device)
    except Exception as e:
        print(f"Could not release the boards' transport locks ({e}): if the stretch_body_server does not "
              'start, run stretch_body_server --restart.')


def flash_board(device: str, steps: Any, upload: Callable[[str], bool]) -> bool:
    """
    Upload and verify one board, in the order REx_firmware_updater uses.

    Args:
        device: The board, e.g. 'hello-motor-arm'.
        steps: The post_flash_steps() object.
        upload: Uploads the new firmware to the board it is given; returns whether it did.

    Returns:
        True if the board's port appeared, and it flashed, came back at the target version
        and, for a stepper, got its calibration back.
    """
    if device == 'hello-esp32':
        # A stale udev rule (wrong serial) keeps /dev/hello-esp32 from appearing: re-pin it to
        # the board on the bus first. Older stretch4_body has no such check.
        from stretch4_body.core.factory import hello_device_utils as hdu
        if hasattr(hdu, 'ensure_esp32_udev'):
            hdu.ensure_esp32_udev(timeout=5.0)
    # Before anything opens the port: stretch4_body keeps the lock of a board it fails to open
    if not wait_for_port(device):
        return False
    # Read before flashing: flash_stepper_calibration() writes it back
    steps.stepper_type = None
    steps.extract_stepper_type(device)
    if not upload(device):
        return False
    if not steps.wait_on_return_to_bus(device):
        return False
    time.sleep(3.0)  # As REx_firmware_updater: let the board get ready for comms
    return (steps.verify_establish_comms(device)
            and steps.verify_firmware_version(device)
            and steps.flash_stepper_calibration(device)
            and steps.wait_on_return_to_bus(device))


def ready_to_flash(devices: list[str]) -> bool:
    """
    Check what flashing needs before anything is touched: arduino-cli, and the encoder
    calibration YAML of every stepper, which is written back to its flash afterwards.

    Args:
        devices: The boards to flash.

    Returns:
        True if they can be flashed; otherwise the reason is printed.
    """
    from stretch4_body.core.factory import firmware_utils as fwu

    for device in devices:
        if SKETCHES[device] == STEPPER_SKETCH and not fwu.does_stepper_have_encoder_calibration_YAML(device):
            print(f'No encoder calibration YAML for {device}: run REx_stepper_calibration_flash_to_YAML {device} '
                  'first. Nothing was flashed.')
            return False
    if not fwu.check_arduino_cli_install(no_prompts=True):
        print('arduino-cli is not set up, so the firmware cannot be flashed. Nothing was flashed.')
        return False
    return True


def flash_boards(targets: dict[str, Any], source: str, upload: Callable[[str], bool]) -> bool:
    """
    Flash and verify boards one by one, with the stretch_body_server stopped meanwhile.

    Args:
        targets: Mapping from board to the FirmwareVersion to flash, in order.
        source: Where the firmware comes from, for the messages.
        upload: See flash_board().

    Returns:
        True if every board flashed and verified. Stops at the first board that fails.
    """
    from stretch4_body.utils import server_power

    steps = post_flash_steps(targets)
    # Flashing needs the boards' serial ports, which the server holds while it runs
    stopped, was_running = server_power.stop_server_for_power_change(reason='flash the firmware', assume_yes=True)
    if not stopped:
        print('The stretch_body_server must be stopped to flash firmware. Nothing was flashed.')
        return False
    try:
        for device, target in targets.items():
            print(f'\n#### {device}: flashing {target.to_string()} {source} ####')
            if not flash_board(device, steps, upload):
                print(f'{device} did not flash and verify. Power cycle the robot and try again.')
                return False
    finally:
        # The server can't open a board while this process holds its lock
        release_transport_locks()
        server_power.resume_server(was_running, assume_yes=True)
    return True


def flash_binaries(versions: dict[str, str]) -> bool:
    """
    Flash boards with the release binaries of given firmware versions.

    Args:
        versions: Mapping from board to version, spelled as its binary is named (e.g.
            'hello_pimu2.v0.1.39p13').

    Returns:
        True if every board flashed and verified. Stops at the first board that fails.
    """
    from stretch4_body.core.factory import firmware_utils as fwu
    from stretch4_body.core.factory.firmware_version import FirmwareVersion

    def upload(device: str) -> bool:
        return fwu.flash_firmware_update(device, versions[device], os.path.realpath(f'/dev/{device}'), False)

    devices = [d for d in FLASH_ORDER if d in versions]
    if not ready_to_flash(devices):
        return False
    if not flash_boards({d: FirmwareVersion(versions[d]) for d in devices}, 'from its release binary', upload):
        return False
    print('\nFlashed ' + ', '.join(f'{d} with {versions[d]}' for d in devices) + '.')
    return True


def flash_from_tag(repo: str, tag: str, devices: list[str]) -> bool:
    """
    Flash the given boards with the firmware a release tag of stretch_firmware_ii builds.

    Nothing is flashed unless every stepper has its encoder calibration YAML, arduino-cli
    is set up, the tag checks out, and every board's target version can be read.

    Args:
        repo: Path of the stretch_firmware_ii clone.
        tag: The release tag.
        devices: The boards to flash.

    Returns:
        True if every board flashed and verified. Stops at the first board that fails.
    """
    from stretch4_body.core.factory.firmware_version import FirmwareVersion

    def upload(device: str) -> bool:
        return subprocess.call([sys.executable, 'compile_and_upload.py', SKETCHES[device], f'/dev/{device}'],
                               cwd=repo) == 0

    devices = [d for d in FLASH_ORDER if d in devices]
    if not ready_to_flash(devices):
        return False

    original = checkout_tag(repo, tag)
    if original is None:
        print('Nothing was flashed.')
        return False
    try:
        targets = {}
        for device in devices:
            version = source_firmware_version(repo, 'HEAD', SKETCHES[device])
            if version is None:
                print(f'Could not read the firmware version of {SKETCHES[device]} at {tag}. Nothing was flashed.')
                return False
            targets[device] = FirmwareVersion(version)
        if not flash_boards(targets, f'built from {tag}', upload):
            return False
    finally:
        restore_checkout(repo, original)
    print(f'\nFlashed {", ".join(devices)} with the firmware of {tag}.')
    return True


def main(argv: list[str] | None = None) -> int:
    """
    Entry point: flash the boards named on the command line.

    Args:
        argv: Arguments, or None to use sys.argv.

    Returns:
        Process exit status: 0 if every board flashed and verified, else 1.
    """
    parser = argparse.ArgumentParser(prog='python3 -m stretch4_install.updaters.firmware_source',
                                     description='Flash firmware built from a release tag of stretch_firmware_ii, or '
                                                 'release binaries.')
    parser.add_argument('--repo', help='Path of the stretch_firmware_ii clone')
    parser.add_argument('--tag', help='The release tag to build')
    parser.add_argument('--binaries', action='store_true',
                        help='Flash release binaries instead: each board is given as DEVICE=VERSION')
    parser.add_argument('devices', nargs='+', metavar='DEVICE', help=f'Boards to flash: {", ".join(SKETCHES)}')
    args = parser.parse_args(argv)
    if args.binaries == bool(args.repo and args.tag):
        parser.error('give either --repo and --tag, or --binaries')
    versions = dict(d.partition('=')[::2] for d in args.devices)
    for device, version in versions.items():
        if device not in SKETCHES or bool(version) != args.binaries:
            parser.error(f'{device}: expected {"DEVICE=VERSION" if args.binaries else "DEVICE"}, with one of the '
                         f'boards {", ".join(SKETCHES)}')
    try:
        if args.binaries:
            return 0 if flash_binaries(versions) else 1
        return 0 if flash_from_tag(args.repo, args.tag, args.devices) else 1
    except ImportError:
        print(BODY_MISSING)
        return 1


if __name__ == '__main__':
    sys.exit(main())
