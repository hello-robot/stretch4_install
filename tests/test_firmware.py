"""Tests of stretch_update_firmware, with the stretch4_body firmware tools replaced by fakes."""

import functools
import subprocess
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

from stretch4_install.updaters import firmware, tag_undo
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

    def is_protocol_supported(self, device: str, protocol: str) -> bool:
        """
        Whether stretch4_body supports a firmware protocol: every one but p12 here.

        Args:
            device: The board.
            protocol: The protocol, e.g. 'p13'.

        Returns:
            True if it does.
        """
        return protocol != 'p12'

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


TAG = 'v2026.12.9_1'
REPO = '/home/robot/repos/stretch_firmware_ii'
SOURCE_VERSIONS = {'hello_pimu2': 'hello-pimu2.v0.1.13p13', 'hello_stepper2': 'hello-stepper2.v0.1.8p8',
                   'hello_esp': 'hello-esp.v0.2.0p1', 'hello_pixart_j3': 'hello-pixart-j3.v0.1.0p1'}


def run_tag_check(installed: FakeInstalled, clone: bool = True, local_tag: bool = True,
                  remote: tuple[bool, str] = (True, 'tagsha'), fetched: bool = True):
    """
    Run the firmware check with a tag.

    Args:
        installed: The installed firmware.
        clone: Whether ~/repos/stretch_firmware_ii is a clone.
        local_tag: Whether the clone already has the tag.
        remote: What looking the tag up on the clone's remote returns.
        fetched: Whether fetching the tag's commit works.

    Returns:
        A tuple of the updater and its check result.
    """
    def git(repo: str, *cmd: str, **_: object) -> tuple[bool, str]:
        if cmd[:2] == ('rev-parse', '--git-dir'):
            return clone, '.git'
        if cmd[:2] == ('rev-parse', '--verify'):
            return local_tag, 'tagsha' if local_tag else ''
        if cmd[:2] == ('remote', 'get-url'):
            return True, 'git@github.com:hello-robot/stretch_firmware_ii.git'
        if cmd[0] == 'fetch':
            return fetched, ''
        raise AssertionError(cmd)

    updater = FirmwareUpdater()
    updater.tag = TAG
    with mock.patch.object(firmware, 'firmware_repo_dir', return_value=REPO), \
            mock.patch.object(firmware.gitutil, 'git', side_effect=git), \
            mock.patch.object(firmware, 'remote_tag_sha', return_value=remote), \
            mock.patch.object(firmware, 'source_firmware_version',
                              side_effect=lambda repo, ref, sketch: SOURCE_VERSIONS[sketch]), \
            mock.patch.object(firmware, 'robot_hardware_present', return_value=True), \
            mock.patch.object(firmware, 'read_installed', return_value=(installed, None)), \
            mock.patch.dict(sys.modules, fake_recommended({'hello-power-periph': 'hello-pimu2.v0.1.40p13'})):
        return updater, updater.check()


def test_tag_without_clone_is_ignored() -> None:
    """
    Without a stretch_firmware_ii clone, the tag is ignored with a warning, and the release binaries
    are checked and flashed as usual.

    Returns:
        None.
    """
    updater, result = run_tag_check(FakeInstalled({'hello-power-periph': 'hello-pimu2.v0.1.13p13'}), clone=False)
    assert any('ignored' in w and TAG in w for w in result.warnings)
    pimu = next(i for i in result.items if i.key == 'hello-power-periph')
    assert pimu.available == 'hello-pimu2.v0.1.40p13'
    with mock.patch('shutil.which', return_value='/usr/bin/REx_firmware_updater'), \
            mock.patch.object(firmware, 'run_command', return_value=True) as run:
        assert updater.apply([pimu], print)
    assert run.call_args.args[0][0] == '/usr/bin/REx_firmware_updater'


def test_tag_check_compares_with_the_source() -> None:
    """
    With a clone that has the tag, each board is compared with the version its sketch has at the tag.

    Returns:
        None.
    """
    installed = FakeInstalled({'hello-power-periph': 'hello_pimu2_v0.1.13p13',
                               'hello-motor-lift': 'hello-stepper2.v0.1.7p8',
                               'hello-esp32': None})
    _, result = run_tag_check(installed)
    items = {i.key: i for i in result.items}
    assert set(items) == set(DEVICES)
    assert items['hello-power-periph'].status == STATUS_OK
    assert (items['hello-motor-lift'].status, items['hello-motor-lift'].action) == (STATUS_UPDATE, 'Flash')
    assert items['hello-motor-lift'].available == f'hello-stepper2.v0.1.8p8 ({TAG})'
    assert items['hello-esp32'].status == STATUS_UPDATE      # Unknown version: flash to be sure
    assert items['hello-motor-arm'].status == STATUS_ERROR   # Not found


def test_tag_not_fetched_is_still_compared() -> None:
    """
    A tag the clone doesn't have yet is fetched to compare versions, so a board already at the
    tag's version isn't flashed. A missing tag, unreachable remote or failed fetch fails the check.

    Returns:
        None.
    """
    installed = FakeInstalled({'hello-power-periph': 'hello_pimu2_v0.1.12p13',
                               'hello-motor-lift': 'hello-stepper2.v0.1.8p8'})
    _, result = run_tag_check(installed, local_tag=False)
    items = {i.key: i for i in result.items}
    assert (items['hello-power-periph'].status, items['hello-power-periph'].available) == \
        (STATUS_UPDATE, f'hello-pimu2.v0.1.13p13 ({TAG})')
    assert (items['hello-motor-lift'].status, items['hello-motor-lift'].action) == (STATUS_OK, '')

    for kwargs in ({'remote': (True, '')}, {'remote': (False, '')}, {'fetched': False}):
        _, result = run_tag_check(installed, local_tag=False, **kwargs)
        assert not result.items and result.exit_code() == EXIT_FAILED


def test_tag_versions_are_read_without_changing_the_clone(tmp_path: Path) -> None:
    """
    With real repos, the versions of a tag only the remote has are read without creating the tag
    or moving the clone.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    def git(repo: Path, *args: str) -> str:
        return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    remote, clone = tmp_path / 'remote', tmp_path / 'clone'
    remote.mkdir()
    git(remote, 'init', '-q', '-b', 'develop')
    git(remote, 'commit', '-qm', 'one', '--allow-empty')
    git(tmp_path, 'clone', '-q', str(remote), str(clone))
    for sketch, version in SOURCE_VERSIONS.items():
        (remote / 'arduino' / sketch).mkdir(parents=True)
        (remote / 'arduino' / sketch / 'Common.h').write_text(f'#define FIRMWARE_VERSION_HR "{version}"\n')
    git(remote, 'add', '.')
    git(remote, 'commit', '-qm', 'two')
    git(remote, 'tag', '-a', TAG, '-m', 'release')
    head = git(clone, 'rev-parse', 'HEAD')

    updater = FirmwareUpdater()
    updater.tag = TAG
    installed = FakeInstalled({'hello-motor-lift': 'hello-stepper2.v0.1.8p8',
                               'hello-motor-arm': 'hello-stepper2.v0.1.7p8'})
    with mock.patch.object(firmware, 'firmware_repo_dir', return_value=str(clone)), \
            mock.patch.object(firmware, 'robot_hardware_present', return_value=True), \
            mock.patch.object(firmware, 'read_installed', return_value=(installed, None)):
        items = {i.key: i for i in updater.check().items}
    assert items['hello-motor-lift'].status == STATUS_OK
    assert items['hello-motor-arm'].available == f'hello-stepper2.v0.1.8p8 ({TAG})'
    assert git(clone, 'tag') == '' and git(clone, 'rev-parse', 'HEAD') == head


def test_install_notes_say_to_lower_the_lift() -> None:
    """
    Before any flashing, with or without a tag, the first note says to lower the lift and stow the wrist.

    Returns:
        None.
    """
    tagged, _ = run_tag_check(FakeInstalled({'hello-motor-lift': 'hello-stepper2.v0.1.7p8'}))
    for updater in (FirmwareUpdater(), tagged):
        note = updater.install_notes([])[0]
        assert 'lower the lift' in note and 'stow the wrist' in note


def test_tag_apply_flashes_from_the_source() -> None:
    """
    With a clone, flashing runs firmware_source in its own process, in a terminal.

    Returns:
        None.
    """
    updater, result = run_tag_check(FakeInstalled({'hello-motor-lift': 'hello-stepper2.v0.1.7p8'}))
    items = [i for i in result.pending()]
    assert any('compile_and_upload.py' in n for n in updater.install_notes(items))
    with mock.patch.object(firmware, 'run_command', return_value=True) as run:
        assert updater.apply(items, print)
    assert run.call_args.args[0] == [sys.executable, '-m', 'stretch4_install.updaters.firmware_source',
                                     '--repo', REPO, '--tag', TAG, 'hello-motor-lift']
    assert run.call_args.kwargs['interactive']


def test_source_firmware_version() -> None:
    """
    A sketch's version is read from FIRMWARE_VERSION_HR in its Common.h at the given ref.

    Returns:
        None.
    """
    common_h = '#define FIRMWARE_VERSION "x"\n#define FIRMWARE_VERSION_HR "hello-pimu2.v0.1.13p13"\n'
    with mock.patch.object(firmware.gitutil, 'git', return_value=(True, common_h)) as git:
        assert firmware.source_firmware_version(REPO, TAG, 'hello_pimu2') == 'hello-pimu2.v0.1.13p13'
    assert git.call_args.args == (REPO, 'show', f'{TAG}:arduino/hello_pimu2/Common.h')
    with mock.patch.object(firmware.gitutil, 'git', return_value=(False, '')):
        assert firmware.source_firmware_version(REPO, TAG, 'hello_pimu2') is None
    assert set(firmware.SKETCHES) == set(DEVICES)


PIMU, LIFT, ARM, ESP, PIXART = ('hello-power-periph', 'hello-motor-lift', 'hello-motor-arm', 'hello-esp32',
                                'hello-pixart-j3')


def flash_tag(installed: dict[str, str | None], ok: bool = True) -> None:
    """
    Flash everything the check with TAG offers, with the flashing itself faked.

    Args:
        installed: Installed version per board, as FakeInstalled takes them.
        ok: Whether flashing succeeds.

    Returns:
        None.
    """
    updater, result = run_tag_check(FakeInstalled(installed))
    with mock.patch.object(firmware, 'run_command', return_value=ok):
        assert updater.apply(result.pending(), print) == ok


def run_undo_check(installed: dict[str, str | None], published: dict[str, list[str]]):
    """
    Check with --undo_tag.

    Args:
        installed: Installed version per board, as FakeInstalled takes them.
        published: The release binaries per board; none at all is what being offline looks like.

    Returns:
        A tuple of the updater, its check result and the items by board.
    """
    module = types.ModuleType('firmware_available')
    module.FirmwareAvailable = lambda use_device: types.SimpleNamespace(
        versions={d: [FakeVersion(v) for v in published.get(d, [])] for d in use_device})
    updater = FirmwareUpdater()
    updater.undo_tag = True
    with mock.patch.object(firmware, 'robot_hardware_present', return_value=True), \
            mock.patch.object(firmware, 'read_installed', return_value=(FakeInstalled(installed), None)), \
            mock.patch.dict(sys.modules, {**fake_recommended({}),
                                          'stretch4_body.core.factory.firmware_available': module}):
        result = updater.check()
    return updater, result, {i.key: i for i in result.items}


def test_undo_tag_flashes_the_version_from_before() -> None:
    """
    Boards flashed with a tag are flashed with the release binary of the version they had before,
    named as the binaries are. Boards the tag didn't flash aren't listed, and after a successful
    undo there is nothing left.

    Returns:
        None.
    """
    flash_tag({PIMU: 'hello-pimu2.v0.1.12p13', LIFT: 'hello-stepper2.v0.1.7p8', ARM: 'hello-stepper2.v0.1.8p8'})
    now = {PIMU: 'hello-pimu2.v0.1.13p13', LIFT: 'hello-stepper2.v0.1.8p8', ARM: 'hello-stepper2.v0.1.8p8'}
    updater, result, items = run_undo_check(now, {PIMU: ['hello_pimu2.v0.1.12p13'],
                                                  LIFT: ['hello_stepper2.v0.1.7p8', 'hello_stepper2.v0.1.8p8']})
    assert set(items) == {PIMU, LIFT}
    assert (items[PIMU].status, items[PIMU].available) == (STATUS_UPDATE, 'hello_pimu2.v0.1.12p13')
    assert 'lower the lift' in updater.install_notes(result.pending())[0]
    with mock.patch.object(firmware, 'run_command', return_value=True) as run:
        assert updater.apply(result.pending(), print)
    assert run.call_args.args[0] == [sys.executable, '-m', 'stretch4_install.updaters.firmware_source', '--binaries',
                                     f'{PIMU}=hello_pimu2.v0.1.12p13', f'{LIFT}=hello_stepper2.v0.1.7p8']
    assert run.call_args.kwargs['interactive']
    assert tag_undo.firmware_records() == {} and not run_undo_check(now, {})[1].items


def test_undo_tag_after_an_interrupted_undo() -> None:
    """
    When flashing stops partway (e.g. the ESP32 powers off the robot), the records are kept: boards
    already back are up to date, and the others are offered again.

    Returns:
        None.
    """
    flash_tag({PIMU: 'hello-pimu2.v0.1.12p13', LIFT: 'hello-stepper2.v0.1.7p8'}, ok=False)
    _, _, items = run_undo_check({PIMU: 'hello-pimu2.v0.1.12p13', LIFT: 'hello-stepper2.v0.1.8p8'},
                                 {LIFT: ['hello_stepper2.v0.1.7p8']})
    assert (items[PIMU].status, items[PIMU].action) == (STATUS_OK, '')
    assert items[LIFT].status == STATUS_UPDATE


def test_undo_tag_leaves_boards_it_cannot_restore() -> None:
    """
    A board is not flashed when its earlier version is unknown, has no release binary or isn't
    supported by stretch4_body, when it was flashed since, or when GitHub can't be reached.

    Returns:
        None.
    """
    before = {PIMU: 'hello-pimu2.v0.1.8p12', LIFT: 'hello-stepper2.v0.1.6p8', ARM: 'hello-stepper2.v0.1.7p8',
              ESP: 'hello-esp.v0.1.9p1', PIXART: None}
    flash_tag(before)
    now = {PIMU: 'hello-pimu2.v0.1.13p13', LIFT: 'hello-stepper2.v0.1.8p8', ARM: 'hello-stepper2.v0.1.9p8',
           ESP: 'hello-esp.v0.2.0p1', PIXART: None}
    published = {PIMU: ['hello_pimu2.v0.1.8p12'], LIFT: ['hello_stepper2.v0.1.6p8'],
                 ARM: ['hello_stepper2.v0.1.7p8'], ESP: ['hello_esp.v0.2.0p1']}
    _, result, items = run_undo_check(now, published)
    assert [i.key for i in result.pending()] == [LIFT]
    assert items[PIMU].status == STATUS_ERROR and 'p12 is not supported' in items[PIMU].detail
    assert items[ESP].status == STATUS_ERROR and 'no release binary' in items[ESP].detail
    assert items[ARM].status == items[PIXART].status == STATUS_INFO

    _, result, _ = run_undo_check(now, {})
    assert not result.pending() and not result.complete


def test_undo_tag_goes_back_to_before_the_first_release() -> None:
    """
    Flashing a second release keeps the version from before the first; flashing the latest
    firmware without a tag ends the undo.

    Returns:
        None.
    """
    flash_tag({LIFT: 'hello-stepper2.v0.1.6p8'})
    tag_undo.record_firmware(LIFT, 'hello_stepper2.v0.1.8p8', 'hello_stepper2.v0.1.9p8', 'v2026.12.16_1', print)
    _, _, items = run_undo_check({LIFT: 'hello-stepper2.v0.1.9p8'}, {LIFT: ['hello_stepper2.v0.1.6p8']})
    assert items[LIFT].available == 'hello_stepper2.v0.1.6p8'

    item = UpdateItem(key=LIFT, name=LIFT, status=STATUS_UPDATE, action='Flash')
    with mock.patch('shutil.which', return_value='/usr/bin/REx_firmware_updater'), \
            mock.patch.object(firmware, 'run_command', return_value=True):
        assert FirmwareUpdater().apply([item], print)
    assert tag_undo.firmware_records() == {}
