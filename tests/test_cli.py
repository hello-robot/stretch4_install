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
    with mock.patch('shutil.which', side_effect=lambda c: c), mock.patch('subprocess.call', side_effect=codes) as call:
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
    with mock.patch('shutil.which', side_effect=lambda c: c), mock.patch('subprocess.run', side_effect=[good, bad]):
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
                        'stretch_update_services', 'stretch_install_system', 'stretch_update_firmware']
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


TAG = 'v2026.12.9_1'


@pytest.mark.parametrize('argv, extra', [
    (['--tag', TAG], ['--auto_install', '--tag', TAG]),
    (['--tag', TAG, '--yes'], ['--auto_install', '--tag', TAG, '--yes']),
])
def test_stretch_update_tag_runs_every_tool_with_it(argv: list[str], extra: list[str]) -> None:
    """
    stretch_update --tag installs the release by running every tool with --auto_install --tag.

    Args:
        argv: stretch_update's arguments.
        extra: The arguments each tool should get.

    Returns:
        None.
    """
    with mock.patch.object(sys, 'argv', ['stretch_update', *argv]), \
            mock.patch('stretch4_install.releases.list_release_tags', return_value=[TAG]), \
            mock.patch.object(cli, '_run_each', return_value=(0, [])) as run_each:
        assert cli.stretch_update() == 0
    commands, passed = run_each.call_args.args[:2]
    assert commands[0] == 'stretch_update_python_packages'   # stretch4_install moves to the release first
    assert passed == extra


@pytest.mark.parametrize('tag, tags', [('v2026.12.9_2', [TAG]), ('main', [TAG]), (TAG, OSError('offline'))])
def test_stretch_update_unknown_tag_installs_nothing(tag: str, tags: list[str] | Exception,
                                                     capsys: pytest.CaptureFixture) -> None:
    """
    A tag that isn't a release, or that can't be confirmed as one, installs nothing.

    Args:
        tag: The requested tag.
        tags: The releases on GitHub, or the error listing them raises.
        capsys: Pytest's output capture.

    Returns:
        None.
    """
    with mock.patch.object(sys, 'argv', ['stretch_update', '--tag', tag]), \
            mock.patch('stretch4_install.releases.list_release_tags', side_effect=[tags]
                       if not isinstance(tags, Exception) else tags), \
            mock.patch.object(cli, '_run_each') as run_each:
        assert cli.stretch_update() == 1
    run_each.assert_not_called()
    assert capsys.readouterr().out.strip()


def test_stretch_update_list_tags(capsys: pytest.CaptureFixture) -> None:
    """
    --list-tags prints the releases newest first, and exits 1 when GitHub can't be reached.

    Args:
        capsys: Pytest's output capture.

    Returns:
        None.
    """
    with mock.patch.object(sys, 'argv', ['stretch_update', '--list-tags']), \
            mock.patch('stretch4_install.releases.list_release_tags', return_value=['v2026.12.9_2', TAG]):
        assert cli.stretch_update() == 0
    assert capsys.readouterr().out.split() == ['v2026.12.9_2', TAG]
    with mock.patch.object(sys, 'argv', ['stretch_update', '--list-tags']), \
            mock.patch('stretch4_install.releases.list_release_tags', side_effect=OSError('offline')):
        assert cli.stretch_update() == 1


@pytest.mark.parametrize('yes', [[], ['--yes']])
def test_stretch_update_undo_tag(yes: list[str]) -> None:
    """
    stretch_update --undo_tag runs the tools that can undo, the firmware after the Python packages
    since it may need the stretch4_body from before the release.

    Args:
        yes: --yes, or nothing.

    Returns:
        None.
    """
    with mock.patch.object(sys, 'argv', ['stretch_update', '--undo_tag', *yes]), \
            mock.patch.object(cli, '_run_each', return_value=(0, [])) as run_each:
        assert cli.stretch_update() == 0
    assert run_each.call_args.args == (['stretch_update_python_packages', 'stretch_update_ros_workspace',
                                        'stretch_update_firmware'],
                                       ['--auto_install', '--undo_tag', *yes])


def test_tool_undo_tag(capsys: pytest.CaptureFixture) -> None:
    """
    A tool that can undo takes --undo_tag, but not with --tag; other tools don't have it.

    Args:
        capsys: Pytest's output capture.

    Returns:
        None.
    """
    updater = FakeUpdater([update_item()])
    with pytest.raises(SystemExit):
        run_cli(updater, ['--undo_tag'])
    updater.can_undo_tag = True
    with pytest.raises(SystemExit):
        run_cli(updater, ['--undo_tag', '--tag', TAG])
    assert run_cli(updater, ['--undo_tag', '--yes']) == 0
    assert updater.undo_tag and updater.applied
    assert 'Fake: restored.' in capsys.readouterr().out


@pytest.mark.parametrize('argv', [['--tag', TAG, '--auto_install'], ['--list-tags', '--yes'],
                                  ['--tag', TAG, '--list-tags'], ['--tag', TAG, '--undo_tag']])
def test_stretch_update_invalid_tag_flags(argv: list[str]) -> None:
    """
    --tag and --list-tags don't combine with other modes, and --list-tags doesn't take --yes.

    Args:
        argv: stretch_update's arguments.

    Returns:
        None.
    """
    with mock.patch.object(sys, 'argv', ['stretch_update', *argv]), \
            mock.patch.object(cli, '_run_each') as run_each, pytest.raises(SystemExit):
        cli.stretch_update()
    run_each.assert_not_called()


def test_tool_tag_is_set_before_check() -> None:
    """
    A tool's --tag reaches the updater before it checks, and a non-release tag is refused.

    Returns:
        None.
    """
    updater = FakeUpdater([ok_item()])
    with mock.patch.object(updater, 'check', wraps=lambda: (setattr(updater, 'seen', updater.tag),
                                                            updater.result)[1]):
        assert run_cli(updater, ['--check', '--tag', TAG]) == EXIT_UP_TO_DATE
    assert updater.seen == TAG
    with pytest.raises(SystemExit):
        run_cli(FakeUpdater([ok_item()]), ['--check', '--tag', 'main'])


@pytest.mark.parametrize('extra, capture_json, status', [
    (['--check'], False, 1), (['--check', '--json'], True, 1), (['--auto_install', '--tag', TAG], False, 0),
])
def test_run_each_missing_tool(extra: list[str], capture_json: bool, status: int, capsys) -> None:
    """
    A tool that isn't installed fails the run without stopping it; a release from before the tool existed skips it.

    Args:
        extra: The arguments each tool gets.
        capture_json: Whether the JSON output is collected.
        status: The expected exit status.
        capsys: Pytest's output capture.

    Returns:
        None.
    """
    with mock.patch.object(cli.shutil, 'which', side_effect=lambda c: None if c == 'missing' else '/bin/true'), \
            mock.patch.object(cli.subprocess, 'call', return_value=0) as call, \
            mock.patch.object(cli.subprocess, 'run', return_value=mock.Mock(stdout='{}', returncode=0)) as run:
        code, results = cli._run_each(['missing', 'present'], extra, capture_json=capture_json)
    assert code == status
    assert (run if capture_json else call).call_count == 1
    assert 'missing' in (str(results) if capture_json else capsys.readouterr().out)
