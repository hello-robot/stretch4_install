"""Unit tests for the stretch_update_* updaters that don't touch the system."""

import os
from unittest import mock

import pytest

from stretch4_install.paths import factory_os_dir
from stretch4_install.updaters import base, services
from stretch4_install.updaters.base import (
    EXIT_FAILED,
    EXIT_UP_TO_DATE,
    EXIT_UPDATES,
    STATUS_ERROR,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_OPTIONAL,
    STATUS_UPDATE,
    CheckResult,
    UpdateItem,
    Updater,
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


def test_install_asks_the_updater_questions() -> None:
    """
    After the install is confirmed, each question is asked and its answer reaches apply();
    --yes answers yes to all of them.

    Returns:
        None.
    """
    class Asking(Updater):
        title = 'Asking'

        def questions(self, items: list[UpdateItem]) -> list[tuple[str, str]]:
            return [('a', 'A?'), ('b', 'B?')]

        def apply(self, items: list[UpdateItem], log) -> bool:
            self.seen = dict(self.answers)
            return True

    item = UpdateItem(key='x', name='x', status=STATUS_UPDATE, action='Install')
    updater = Asking()
    with mock.patch.object(base, 'confirm', side_effect=[True, True, False]) as ask:
        assert base.install(updater, [item], assume_yes=False) == 0
    assert [c.args[0] for c in ask.call_args_list][1:] == ['A?', 'B?']
    assert updater.seen == {'a': True, 'b': False}

    with mock.patch.object(base, 'confirm') as ask:
        assert base.install(updater, [item], assume_yes=True) == 0
    ask.assert_not_called()
    assert updater.seen == {'a': True, 'b': True}


def test_install_passes_question_defaults() -> None:
    """
    A question's default reaches confirm(); a question without one defaults to no.

    Returns:
        None.
    """
    class Asking(Updater):
        title = 'Asking'

        def questions(self, items: list[UpdateItem]) -> list[base.Question]:
            return [('a', 'A?', True), ('b', 'B?')]

        def apply(self, items: list[UpdateItem], log) -> bool:
            return True

    item = UpdateItem(key='x', name='x', status=STATUS_UPDATE, action='Install')
    with mock.patch.object(base, 'confirm', return_value=True) as ask:
        assert base.install(Asking(), [item], assume_yes=False) == 0
    assert [c.args for c in ask.call_args_list][1:] == [('A?', True), ('B?', False)]


@pytest.mark.parametrize('default, reply, expected', [
    (False, '', False),
    (True, '', True),
    (True, 'n', False),
    (False, 'y', True),
    (True, 'yes', True),
])
def test_confirm_default(default: bool, reply: str, expected: bool) -> None:
    """
    An empty reply gives the default, shown as [Y/n] or [y/N]; y or n overrides it.

    Args:
        default: The default answer.
        reply: What the user types.
        expected: The answer confirm() should return.

    Returns:
        None.
    """
    with mock.patch.object(base.sys.stdin, 'isatty', return_value=True), \
            mock.patch('builtins.input', return_value=reply) as ask:
        assert base.confirm('Q?', default) == expected
    assert ask.call_args.args[0] == ('Q? [Y/n] ' if default else 'Q? [y/N] ')



def checklist_items() -> list[UpdateItem]:
    """
    Three pending items.

    Returns:
        The items, keyed a, b and c.
    """
    return [UpdateItem(key=k, name=f'package-{k}', status=STATUS_UPDATE, action='Install') for k in 'abc']


def test_checklist_keys() -> None:
    """
    Every item starts checked; space toggles the cursor's item, the arrows wrap around, a checks or
    unchecks all, enter confirms and q or Esc cancels.

    Returns:
        None.
    """
    checklist = base.Checklist(checklist_items())
    assert [i.key for i in checklist.chosen()] == ['a', 'b', 'c']
    assert checklist.key(' ') is None
    assert [i.key for i in checklist.chosen()] == ['b', 'c']
    checklist.key('\x1b[B')
    checklist.key('j')
    checklist.key(' ')
    assert [i.key for i in checklist.chosen()] == ['b']
    checklist.key('\x1b[B')                     # Wraps to the first item
    assert checklist.cursor == 0
    checklist.key('\x1b[A')
    assert checklist.cursor == 2
    checklist.key('a')
    assert len(checklist.chosen()) == 3          # Not all were checked: check them all
    checklist.key('a')
    assert checklist.chosen() == []
    assert checklist.key('\r') == 'done' and checklist.key('\n') == 'done'
    assert checklist.key('q') == 'cancel' and checklist.key('\x1b') == 'cancel'
    assert checklist.key('z') is None


def test_checklist_lines_fit_the_terminal() -> None:
    """
    Each item is one line with its checkbox, cut to the terminal's width.

    Returns:
        None.
    """
    items = checklist_items()
    items[1].detail = 'x' * 200
    checklist = base.Checklist(items)
    checklist.key(' ')
    lines = checklist.lines(60)
    assert lines[0].startswith('> [ ] ') and 'package-a' in lines[0]
    assert lines[1].startswith('  [x] ') and len(lines[1]) <= 59 and lines[1].endswith('…')


@pytest.mark.parametrize('chosen, code, applied', [
    (['b'], 0, ['b']),
    ([], 1, None),          # Nothing left checked
    (None, 1, None),        # Cancelled
])
def test_install_uses_the_checklist_on_a_terminal(chosen: list[str] | None, code: int,
                                                  applied: list[str] | None) -> None:
    """
    On a terminal, the items checked are installed, without a separate confirmation.

    Args:
        chosen: Keys of the items checked, or None if cancelled.
        code: The expected exit status.
        applied: Keys of the items applied, or None if apply isn't called.

    Returns:
        None.
    """
    class Recording(Updater):
        title = 'Recording'

        def apply(self, items: list[UpdateItem], log) -> bool:
            self.applied = [i.key for i in items]
            return True

    items = checklist_items()
    updater = Recording()
    updater.applied = None
    picked = None if chosen is None else [i for i in items if i.key in chosen]
    with mock.patch.object(base, 'can_choose', return_value=True), \
            mock.patch.object(base, 'choose', return_value=picked), \
            mock.patch.object(base, 'confirm') as ask:
        assert base.install(updater, items, assume_yes=False) == code
    ask.assert_not_called()
    assert updater.applied == applied


def test_install_without_a_terminal_or_with_yes_skips_the_checklist() -> None:
    """
    --yes installs everything, and without a terminal the plan is confirmed as a whole.

    Returns:
        None.
    """
    class Recording(Updater):
        title = 'Recording'

        def apply(self, items: list[UpdateItem], log) -> bool:
            self.applied = [i.key for i in items]
            return True

    updater = Recording()
    with mock.patch.object(base, 'can_choose', return_value=True), mock.patch.object(base, 'choose') as pick:
        assert base.install(updater, checklist_items(), assume_yes=True) == 0
    pick.assert_not_called()
    assert updater.applied == ['a', 'b', 'c']

    with mock.patch.object(base, 'can_choose', return_value=False), \
            mock.patch.object(base, 'choose') as pick, mock.patch.object(base, 'confirm', return_value=True):
        assert base.install(updater, checklist_items(), assume_yes=False) == 0
    pick.assert_not_called()
