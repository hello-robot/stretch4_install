"""Tests of flashing firmware built from a release tag, with stretch4_body and the boards replaced by fakes."""

import subprocess
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

from stretch4_install.updaters import firmware_source

TAG = 'v2026.12.9_1'
REPO = '/repos/stretch_firmware_ii'


class FakeSteps:
    """Stands in for stretch4_body's FirmwareUpdater, recording each post-flash step."""

    calls: list[tuple[str, str]] = []
    fail_step: str | None = None

    def _step(self, name: str, device: str) -> bool:
        """
        Record a step.

        Args:
            name: The step's method name.
            device: The board.

        Returns:
            False for the step named by fail_step, else True.
        """
        FakeSteps.calls.append((name, device))
        return name != FakeSteps.fail_step

    def extract_stepper_type(self, device: str) -> None:
        """
        Record reading the stepper type.

        Args:
            device: The board.

        Returns:
            None.
        """
        self._step('extract_stepper_type', device)

    def wait_on_return_to_bus(self, device: str) -> bool:
        """
        Record waiting for the board.

        Args:
            device: The board.

        Returns:
            Whether the step succeeds.
        """
        return self._step('wait_on_return_to_bus', device)

    def verify_establish_comms(self, device: str) -> bool:
        """
        Record the comms check.

        Args:
            device: The board.

        Returns:
            Whether the step succeeds.
        """
        return self._step('verify_establish_comms', device)

    def verify_firmware_version(self, device: str) -> bool:
        """
        Record the version check.

        Args:
            device: The board.

        Returns:
            Whether the step succeeds.
        """
        return self._step('verify_firmware_version', device)

    def flash_stepper_calibration(self, device: str) -> bool:
        """
        Record the calibration restore.

        Args:
            device: The board.

        Returns:
            Whether the step succeeds.
        """
        return self._step('flash_stepper_calibration', device)


@pytest.fixture
def body() -> types.SimpleNamespace:
    """
    Fake stretch4_body modules, patched into sys.modules.

    Returns:
        The fakes: calibration (boards with an encoder calibration YAML), arduino (whether
        arduino-cli is set up), server (a Mock of server_power), steps (FakeSteps),
        flash_binary (a Mock of flash_firmware_update), missing (boards whose /dev port is
        absent), and events (the transport locks released and the server resumes, in order).
    """
    FakeSteps.calls, FakeSteps.fail_step = [], None
    fakes = types.SimpleNamespace(calibration={'hello-motor-lift', 'hello-motor-arm'}, arduino=True,
                                  server=mock.Mock(), steps=FakeSteps, missing=set(), events=[])
    fakes.server.stop_server_for_power_change.return_value = (True, True)
    fakes.server.resume_server.side_effect = lambda *a, **k: fakes.events.append('resume_server')
    hello_utils = types.ModuleType('hello_utils')
    hello_utils.free_transport_filelock = lambda d: fakes.events.append(('free', d))

    utils = types.ModuleType('firmware_utils')
    utils.does_stepper_have_encoder_calibration_YAML = lambda d: d in fakes.calibration
    utils.check_arduino_cli_install = lambda no_prompts: fakes.arduino
    utils.flash_firmware_update = fakes.flash_binary = mock.Mock(return_value=True)
    version = types.ModuleType('firmware_version')
    version.FirmwareVersion = lambda text: types.SimpleNamespace(to_string=lambda: text)
    updater = types.ModuleType('firmware_updater')
    updater.FirmwareUpdater = FakeSteps
    modules = {'stretch4_body': types.ModuleType('stretch4_body'),
               'stretch4_body.core': types.ModuleType('stretch4_body.core'),
               'stretch4_body.core.factory': types.ModuleType('stretch4_body.core.factory'),
               'stretch4_body.core.factory.firmware_utils': utils,
               'stretch4_body.core.factory.firmware_version': version,
               'stretch4_body.core.factory.firmware_updater': updater,
               'stretch4_body.core.hello_utils': hello_utils,
               'stretch4_body.utils': types.ModuleType('stretch4_body.utils'),
               'stretch4_body.utils.server_power': fakes.server}
    modules['stretch4_body.core.factory'].firmware_utils = utils
    modules['stretch4_body.core'].hello_utils = hello_utils
    modules['stretch4_body.utils'].server_power = fakes.server
    with mock.patch.dict(sys.modules, modules), \
            mock.patch.object(firmware_source, 'port_present', side_effect=lambda d: d not in fakes.missing):
        yield fakes


def flash(devices: list[str], upload_status: int = 0, checkout: str | None = 'develop'):
    """
    Run flash_from_tag with git, the version lookup and compile_and_upload.py faked.

    Args:
        devices: The boards to flash.
        upload_status: Exit status of compile_and_upload.py.
        checkout: What checkout_tag() returns.

    Returns:
        A tuple of the result, the subprocess.call mock, and the restore_checkout mock.
    """
    with mock.patch.object(firmware_source, 'checkout_tag', return_value=checkout), \
            mock.patch.object(firmware_source, 'restore_checkout') as restore, \
            mock.patch.object(firmware_source, 'source_firmware_version', return_value='hello-x.v0.1.0p1'), \
            mock.patch.object(firmware_source.subprocess, 'call', return_value=upload_status) as call, \
            mock.patch.object(firmware_source.time, 'sleep'):
        return firmware_source.flash_from_tag(REPO, TAG, devices), call, restore


def test_flashes_in_order_then_restores_calibration(body: types.SimpleNamespace) -> None:
    """
    Boards are flashed with compile_and_upload.py, the power board last, each followed by the
    post-flash checks and calibration restore, with the server stopped once and started again.

    Args:
        body: The fake stretch4_body modules.

    Returns:
        None.
    """
    ok, call, restore = flash(['hello-motor-lift', 'hello-power-periph'])
    assert ok
    assert [c.args[0] for c in call.call_args_list] == [
        [sys.executable, 'compile_and_upload.py', 'hello_stepper2', '/dev/hello-motor-lift'],
        [sys.executable, 'compile_and_upload.py', 'hello_pimu2', '/dev/hello-power-periph']]
    assert all(c.kwargs['cwd'] == REPO for c in call.call_args_list)
    steps = ['extract_stepper_type', 'wait_on_return_to_bus', 'verify_establish_comms', 'verify_firmware_version',
             'flash_stepper_calibration', 'wait_on_return_to_bus']
    assert body.steps.calls == [(s, 'hello-motor-lift') for s in steps] + [(s, 'hello-power-periph') for s in steps]
    body.server.stop_server_for_power_change.assert_called_once()
    body.server.resume_server.assert_called_once_with(True, assume_yes=True)
    restore.assert_called_once_with(REPO, 'develop')


@pytest.mark.parametrize('ok', [True, False])
def test_flashes_release_binaries(body: types.SimpleNamespace, ok: bool) -> None:
    """
    --binaries flashes the release binary of each board's version, with the same checks and
    calibration restore; a failed flash stops there, and the server is started again either way.

    Args:
        body: The fake stretch4_body modules.
        ok: Whether flashing works.

    Returns:
        None.
    """
    body.flash_binary.return_value = ok
    with mock.patch.object(firmware_source.time, 'sleep'), \
            mock.patch.object(firmware_source.os.path, 'realpath', side_effect=lambda p: p + '-port'):
        status = firmware_source.main(['--binaries', 'hello-motor-lift=hello_stepper2.v0.1.7p8',
                                       'hello-power-periph=hello_pimu2.v0.1.12p13'])
    assert status == (0 if ok else 1)
    calls = [c.args for c in body.flash_binary.call_args_list]
    assert calls[0] == ('hello-motor-lift', 'hello_stepper2.v0.1.7p8', '/dev/hello-motor-lift-port', False)
    assert len(calls) == (2 if ok else 1)
    assert (('verify_establish_comms', 'hello-power-periph') in body.steps.calls) == ok
    body.server.resume_server.assert_called_once_with(True, assume_yes=True)


@pytest.mark.parametrize('argv', [['hello-esp32'], ['--binaries', 'hello-esp32'], ['--binaries', 'nothing=v1'],
                                  ['--repo', REPO, '--tag', TAG, 'hello-esp32=v1'],
                                  ['--repo', REPO, '--tag', TAG, '--binaries', 'hello-esp32=v1']])
def test_main_invalid_arguments(argv: list[str]) -> None:
    """
    Boards are given with a version for --binaries only, and one source of firmware is required.

    Args:
        argv: The arguments.

    Returns:
        None.
    """
    with pytest.raises(SystemExit):
        firmware_source.main(argv)


def test_missing_calibration_flashes_nothing(body: types.SimpleNamespace) -> None:
    """
    A stepper without its encoder calibration YAML stops everything before the server or checkout is touched.

    Args:
        body: The fake stretch4_body modules.

    Returns:
        None.
    """
    body.calibration = set()
    ok, call, restore = flash(['hello-motor-lift'])
    assert not ok
    call.assert_not_called()
    restore.assert_not_called()
    body.server.stop_server_for_power_change.assert_not_called()


@pytest.mark.parametrize('upload_status, fail_step', [(1, None), (0, 'verify_firmware_version')])
def test_failure_stops_and_restarts_the_server(body: types.SimpleNamespace, upload_status: int,
                                               fail_step: str | None) -> None:
    """
    A failed upload or check stops at that board, but the server is still started again and the
    checkout restored.

    Args:
        body: The fake stretch4_body modules.
        upload_status: Exit status of compile_and_upload.py.
        fail_step: The post-flash step that fails, if any.

    Returns:
        None.
    """
    body.steps.fail_step = fail_step
    ok, call, restore = flash(['hello-motor-lift', 'hello-power-periph'], upload_status=upload_status)
    assert not ok
    assert call.call_count == 1
    assert ('extract_stepper_type', 'hello-power-periph') not in body.steps.calls
    body.server.resume_server.assert_called_once_with(True, assume_yes=True)
    restore.assert_called_once_with(REPO, 'develop')


def test_power_board_is_flashed_last() -> None:
    """
    The power board is flashed after every other board, since its reboot drops them off USB.

    Returns:
        None.
    """
    assert firmware_source.FLASH_ORDER[-1] == 'hello-power-periph'
    assert sorted(firmware_source.FLASH_ORDER) == sorted(firmware_source.DEVICES)


def test_waits_for_a_port_that_appears_late(body: types.SimpleNamespace) -> None:
    """
    A board whose port is missing when its turn comes is flashed once the port appears.

    Args:
        body: The fake stretch4_body modules.

    Returns:
        None.
    """
    checks = iter([False, False, True])
    with mock.patch.object(firmware_source, 'port_present', side_effect=lambda d: next(checks)):
        ok, call, _ = flash(['hello-motor-lift'])
    assert ok
    assert call.call_count == 1


def test_missing_port_is_not_flashed_and_locks_are_released(body: types.SimpleNamespace) -> None:
    """
    A board whose port doesn't appear within the timeout is not opened or flashed, and every
    transport lock is released before the server is started again.

    Args:
        body: The fake stretch4_body modules.

    Returns:
        None.
    """
    body.missing = {'hello-motor-lift'}
    clock = iter(range(0, 1000, 5))
    with mock.patch.object(firmware_source.time, 'monotonic', side_effect=lambda: next(clock)):
        ok, call, restore = flash(['hello-motor-lift', 'hello-power-periph'])
    assert not ok
    call.assert_not_called()
    assert body.steps.calls == []
    assert body.events == [('free', d) for d in firmware_source.DEVICES] + ['resume_server']
    restore.assert_called_once_with(REPO, 'develop')


def test_failed_checkout_flashes_nothing(body: types.SimpleNamespace) -> None:
    """
    When the tag can't be checked out, the server isn't stopped and nothing is uploaded.

    Args:
        body: The fake stretch4_body modules.

    Returns:
        None.
    """
    ok, call, restore = flash(['hello-power-periph'], checkout=None)
    assert not ok
    call.assert_not_called()
    restore.assert_not_called()
    body.server.stop_server_for_power_change.assert_not_called()


def test_main_without_stretch4_body(capsys: pytest.CaptureFixture) -> None:
    """
    Without stretch4_body, main exits 1 and says to install the Python packages.

    Args:
        capsys: Pytest's output capture.

    Returns:
        None.
    """
    # None in sys.modules makes an import fail, even if a test left the real package imported
    blocked = dict.fromkeys(['stretch4_body', 'stretch4_body.core', 'stretch4_body.core.factory',
                             'stretch4_body.core.factory.firmware_utils'])
    with mock.patch.dict(sys.modules, blocked):
        assert firmware_source.main(['--repo', REPO, '--tag', TAG, 'hello-esp32']) == 1
    assert firmware_source.BODY_MISSING in capsys.readouterr().out


def git(repo: Path, *args: str) -> str:
    """
    Run git in a test repo.

    Args:
        repo: The repo.
        *args: The git arguments.

    Returns:
        Stripped stdout.
    """
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def test_checkout_tag_and_restore(tmp_path: Path) -> None:
    """
    checkout_tag() moves a clean clone to the tag and returns its branch, restore_checkout() moves
    it back, and a clone with uncommitted changes is left alone.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    repo = tmp_path / 'stretch_firmware_ii'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'develop')
    (repo / 'Common.h').write_text('1')
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'one')
    git(repo, 'tag', TAG)
    (repo / 'Common.h').write_text('2')
    git(repo, 'commit', '-qam', 'two')

    assert firmware_source.checkout_tag(str(repo), TAG) == 'develop'
    assert git(repo, 'rev-parse', 'HEAD') == git(repo, 'rev-parse', f'{TAG}^{{commit}}')
    firmware_source.restore_checkout(str(repo), 'develop')
    assert git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'develop'

    (repo / 'Common.h').write_text('dirty')
    assert firmware_source.checkout_tag(str(repo), TAG) is None
    assert git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'develop'
