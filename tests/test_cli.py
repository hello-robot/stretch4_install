"""Tests of the shared stretch_update_* command line and of stretch_update's tool runner."""

import json
import sys
from unittest import mock

import pytest

from stretch4_install import cli
from stretch4_install.updaters.base import (
    EXIT_FAILED,
    EXIT_UP_TO_DATE,
    EXIT_UPDATES,
    STATUS_ERROR,
    STATUS_OK,
    STATUS_OPTIONAL,
    STATUS_UPDATE,
    CheckResult,
    Log,
    UpdateItem,
    Updater,
    run_cli,
)


class FakeUpdater(Updater):
    """An updater that returns a fixed check result and records what it was asked to install."""

    name = 'fake'
    command = 'stretch_update_fake'
    title = 'Fake'

    def __init__(self, items: list[UpdateItem], complete: bool = True, apply_ok: bool = True) -> None:
        """
        Initialize the fake updater.

        Args:
            items: The items check() reports.
            complete: Whether check() reports a complete check.
            apply_ok: What apply() returns.

        Returns:
            None.
        """
        super().__init__()
        self.result = CheckResult(items, complete=complete)
        self.apply_ok = apply_ok
        self.applied: list[UpdateItem] | None = None

    def check(self) -> CheckResult:
        """
        Return the fixed check result.

        Returns:
            The check result given to the constructor.
        """
        return self.result

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Record the items instead of installing them.

        Args:
            items: The items to install.
            log: Unused.

        Returns:
            The apply_ok given to the constructor.
        """
        self.applied = items
        return self.apply_ok


def ok_item() -> UpdateItem:
    """
    Build an up-to-date item.

    Returns:
        The item.
    """
    return UpdateItem(key='ok', name='Current', status=STATUS_OK, installed='1.0')


def update_item() -> UpdateItem:
    """
    Build an item with an update available.

    Returns:
        The item.
    """
    return UpdateItem(key='new', name='Outdated', status=STATUS_UPDATE, installed='1.0', available='2.0',
                      action='Install')


def optional_item() -> UpdateItem:
    """
    Build an optional item, installed only when asked for with --only.

    Returns:
        The item.
    """
    return UpdateItem(key='opt', name='Optional', status=STATUS_OPTIONAL, available='1.0', action='Install')


@pytest.mark.parametrize('items, complete, expected', [
    ([ok_item()], True, EXIT_UP_TO_DATE),
    ([ok_item(), update_item(), optional_item()], True, EXIT_UPDATES),
    ([update_item(), UpdateItem(key='bad', name='Bad', status=STATUS_ERROR)], True, EXIT_FAILED),
    ([ok_item()], False, EXIT_FAILED),
])
def test_check_exit_code_and_installs_nothing(items: list[UpdateItem], complete: bool, expected: int) -> None:
    """
    --check exits 0 / 10 / 1 and never installs.

    Args:
        items: The items the check reports.
        complete: Whether the check completed.
        expected: The expected exit code.

    Returns:
        None.
    """
    updater = FakeUpdater(items, complete=complete)
    assert run_cli(updater, ['--check']) == expected
    assert updater.applied is None


def test_check_json(capsys: pytest.CaptureFixture) -> None:
    """
    --check --json prints only JSON, with each item's pending flag.

    Args:
        capsys: Pytest's output capture.

    Returns:
        None.
    """
    updater = FakeUpdater([ok_item(), update_item(), optional_item()])
    assert run_cli(updater, ['--check', '--json']) == EXIT_UPDATES
    out = json.loads(capsys.readouterr().out)
    assert out['command'] == 'stretch_update_fake'
    assert out['exit_code'] == EXIT_UPDATES and out['complete'] is True
    assert {i['key']: i['pending'] for i in out['items']} == {'ok': False, 'new': True, 'opt': False}


def test_yes_installs_pending_items_only() -> None:
    """
    --auto_install --yes installs updates and missing items, but not optional ones.

    Returns:
        None.
    """
    updater = FakeUpdater([ok_item(), update_item(), optional_item()])
    assert run_cli(updater, ['--auto_install', '--yes']) == 0
    assert [i.key for i in updater.applied] == ['new']


def test_only_installs_optional_items() -> None:
    """
    --only installs the named items that have an action, including optional ones.

    Returns:
        None.
    """
    updater = FakeUpdater([ok_item(), update_item(), optional_item()])
    assert run_cli(updater, ['--yes', '--only', 'opt', 'ok']) == 0
    assert [i.key for i in updater.applied] == ['opt']


@pytest.mark.parametrize('answer, installed', [('y', True), ('n', False), ('', False)])
def test_prompt(answer: str, installed: bool) -> None:
    """
    Without --yes, the tool asks first and installs only on 'y'.

    Args:
        answer: What the user types at the prompt.
        installed: Whether the install should run.

    Returns:
        None.
    """
    updater = FakeUpdater([update_item()])
    with mock.patch.object(sys.stdin, 'isatty', return_value=True), \
            mock.patch('builtins.input', return_value=answer):
        code = run_cli(updater, ['--auto_install'])
    assert (updater.applied is not None) == installed
    assert code == (0 if installed else 1)


def test_no_terminal_declines() -> None:
    """
    Without a terminal to answer the prompt, nothing is installed unless --yes is given.

    Returns:
        None.
    """
    updater = FakeUpdater([update_item()])
    with mock.patch.object(sys.stdin, 'isatty', return_value=False):
        assert run_cli(updater, []) == 1
    assert updater.applied is None


def test_nothing_to_install_and_failed_install() -> None:
    """
    An up-to-date system exits 0 without installing; a failed install exits 1.

    Returns:
        None.
    """
    updater = FakeUpdater([ok_item()])
    assert run_cli(updater, ['--yes']) == 0
    assert updater.applied is None
    assert run_cli(FakeUpdater([update_item()], apply_ok=False), ['--yes']) == 1


@pytest.mark.parametrize('argv', [['--json'], ['--check', '--yes'], ['--check', '--auto_install']])
def test_invalid_flag_combinations(argv: list[str]) -> None:
    """
    Contradictory flags are rejected before anything is checked or installed.

    Args:
        argv: The command line arguments.

    Returns:
        None.
    """
    updater = FakeUpdater([update_item()])
    with pytest.raises(SystemExit) as exc:
        run_cli(updater, argv)
    assert exc.value.code == 2
    assert updater.applied is None


@pytest.mark.parametrize('codes, expected', [
    ([0, 0, 0, 0], 0),
    ([0, 10, 0, 0], 10),
    ([10, 1, 10, 0], 1),
    ([0, 0, 0, 2], 1),
])
def test_run_each_reports_worst_exit_code(codes: list[int], expected: int) -> None:
    """
    stretch_update runs every tool even after one fails, and exits with the worst status.

    Args:
        codes: Each tool's exit status.
        expected: stretch_update's exit status.

    Returns:
        None.
    """
    commands = ['a', 'b', 'c', 'd']
    with mock.patch('subprocess.call', side_effect=codes) as call:
        code, _ = cli._run_each(commands, ['--check'])
    assert code == expected
    assert [c.args[0][1:] for c in call.call_args_list] == [['--check']] * 4


def test_run_each_json_survives_a_crashed_tool() -> None:
    """
    A tool that crashes instead of printing JSON is reported as a failed, incomplete check.

    Returns:
        None.
    """
    good = mock.Mock(returncode=0, stdout=json.dumps({'command': 'a', 'exit_code': 0, 'items': []}), stderr='')
    bad = mock.Mock(returncode=1, stdout='', stderr='Traceback: boom')
    with mock.patch('subprocess.run', side_effect=[good, bad]):
        code, results = cli._run_each(['a', 'b'], ['--check', '--json'], capture_json=True)
    assert code == 1
    assert results[0]['command'] == 'a'
    assert results[1]['command'] == 'b' and results[1]['complete'] is False
    assert 'boom' in results[1]['warnings'][0]


@pytest.mark.parametrize('argv, extra', [
    (['--check'], ['--check']),
    (['--auto_install'], ['--auto_install']),
    (['--auto_install', '--yes'], ['--auto_install', '--yes']),
])
def test_stretch_update_runs_every_tool_in_order(argv: list[str], extra: list[str]) -> None:
    """
    stretch_update --check / --auto_install runs each stretch_update_* tool, in install order.

    Args:
        argv: stretch_update's arguments.
        extra: The arguments each tool should get.

    Returns:
        None.
    """
    with mock.patch.object(sys, 'argv', ['stretch_update', *argv]), \
            mock.patch.object(cli, '_run_each', return_value=(0, [])) as run_each:
        assert cli.stretch_update() == 0
    commands, passed = run_each.call_args.args[:2]
    assert commands == ['stretch_update_python_packages', 'stretch_update_ros_workspace',
                        'stretch_update_services', 'stretch_update_firmware']
    assert passed == extra


@pytest.mark.parametrize('argv', [['--yes'], ['--json'], ['--check', '--auto_install']])
def test_stretch_update_invalid_flags(argv: list[str]) -> None:
    """
    stretch_update rejects contradictory flags instead of opening the GUI or installing.

    Args:
        argv: stretch_update's arguments.

    Returns:
        None.
    """
    with mock.patch.object(sys, 'argv', ['stretch_update', *argv]), \
            mock.patch.object(cli, '_run_each') as run_each, pytest.raises(SystemExit):
        cli.stretch_update()
    run_each.assert_not_called()
