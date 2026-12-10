"""Tests of stretch_update_ros_workspace, with git, rosdep and colcon replaced by fakes."""

import os
from pathlib import Path
from unittest import mock

import pytest

from stretch4_install.updaters import gitutil, ros_workspace
from stretch4_install.updaters.base import EXIT_FAILED, EXIT_UP_TO_DATE, EXIT_UPDATES, STATUS_MISSING, STATUS_OK
from stretch4_install.updaters.ros_workspace import WORKSPACE_KEY, RosWorkspaceUpdater, workspace_dir

REPOS_FILE = """repositories:
  stretch4_ros2:
    type: git
    url: https://github.com/hello-robot/stretch4_ros2
    version: jazzy
  other_repo:
    type: git
    url: https://example.com/other_repo
    version: main
"""


def git_status(name: str, status: str) -> dict:
    """
    Build a gitutil.repo_status() result.

    Args:
        name: Repo folder name.
        status: A GIT_* status.

    Returns:
        The status dict.
    """
    return {'name': name, 'path': f'/ws/src/{name}', 'branch': 'jazzy', 'sha': 'abc1234', 'dirty': False,
            'status': status, 'detail': '', 'behind': 0}


@pytest.fixture
def workspace(tmp_path: Path) -> RosWorkspaceUpdater:
    """
    A built workspace with a .repos file listing stretch4_ros2 and other_repo.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        An updater for that workspace.
    """
    (tmp_path / 'ws' / 'src').mkdir(parents=True)
    (tmp_path / 'ws' / 'install').mkdir()
    (tmp_path / 'ws' / 'install' / 'setup.bash').write_text('')
    (tmp_path / 'test.repos').write_text(REPOS_FILE)
    updater = RosWorkspaceUpdater(ws=str(tmp_path / 'ws'))
    updater.repos_file = str(tmp_path / 'test.repos')
    return updater


@pytest.mark.parametrize('env, expected', [
    ({'STRETCH_AMENT_WS': '/data/ws', 'COLCON_PREFIX_PATH': '/other/install'}, '/data/ws'),
    ({'COLCON_PREFIX_PATH': '/sourced/install:/opt/ros/jazzy'}, '/sourced'),
    ({}, os.path.expanduser('~/ament_ws')),
])
def test_workspace_dir(env: dict[str, str], expected: str) -> None:
    """
    STRETCH_AMENT_WS wins, then the sourced workspace, then ~/ament_ws.

    Args:
        env: Environment variables to set.
        expected: The workspace path.

    Returns:
        None.
    """
    with mock.patch.dict(os.environ, env, clear=False):
        for var in {'STRETCH_AMENT_WS', 'COLCON_PREFIX_PATH'} - set(env):
            os.environ.pop(var, None)
        assert workspace_dir() == expected


def test_missing_workspace(tmp_path: Path) -> None:
    """
    A missing workspace is one item that creates it, run in a terminal since it uses sudo.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    result = RosWorkspaceUpdater(ws=str(tmp_path / 'nope')).check()
    assert [(i.key, i.status, i.needs_terminal) for i in result.items] == [(WORKSPACE_KEY, STATUS_MISSING, True)]
    assert result.exit_code() == EXIT_UPDATES


def test_check_repos(workspace: RosWorkspaceUpdater) -> None:
    """
    Repos behind their remote are updates, and repos in the .repos file but not in src are missing.

    Args:
        workspace: The workspace fixture.

    Returns:
        None.
    """
    with mock.patch.object(gitutil, 'statuses', return_value=[git_status('stretch4_ros2', gitutil.GIT_OK)]):
        result = workspace.check()
    assert {i.key: i.status for i in result.items} == {WORKSPACE_KEY: STATUS_OK, 'stretch4_ros2': STATUS_OK,
                                                       'other_repo': STATUS_MISSING}
    assert [i.key for i in result.pending()] == ['other_repo']

    statuses = [git_status('stretch4_ros2', gitutil.GIT_BEHIND), git_status('other_repo', gitutil.GIT_OK)]
    with mock.patch.object(gitutil, 'statuses', return_value=statuses):
        assert [i.key for i in workspace.check().pending()] == ['stretch4_ros2']

    statuses = [git_status('stretch4_ros2', gitutil.GIT_OK), git_status('other_repo', gitutil.GIT_OK)]
    with mock.patch.object(gitutil, 'statuses', return_value=statuses):
        assert workspace.check().exit_code() == EXIT_UP_TO_DATE

    statuses[0] = git_status('stretch4_ros2', gitutil.GIT_UNREACHABLE)
    with mock.patch.object(gitutil, 'statuses', return_value=statuses):
        assert workspace.check().exit_code() == EXIT_FAILED


def test_apply_creates_missing_workspace(tmp_path: Path) -> None:
    """
    Creating the workspace runs stretch_create_ament_workspace.sh, passing on the install log folder.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    updater = RosWorkspaceUpdater(ws=str(tmp_path / 'ws'))
    item = updater.check().items[0]
    with mock.patch.object(ros_workspace, 'run_command', return_value=True) as run, \
            mock.patch.dict(os.environ, {'STRETCH_INSTALL_LOGDIR': '/logs'}):
        assert updater.apply([item], print)
    cmd = run.call_args.args[0]
    assert cmd[0] == 'bash' and cmd[1].endswith('stretch_create_ament_workspace.sh')
    assert cmd[2:] == ['-w', str(tmp_path / 'ws'), '-l', '/logs']
    assert run.call_args.kwargs['interactive']


def test_apply_clones_pulls_then_rebuilds(workspace: RosWorkspaceUpdater) -> None:
    """
    Missing repos are cloned at the .repos version, outdated ones pulled, then the workspace is rebuilt once.

    Args:
        workspace: The workspace fixture.

    Returns:
        None.
    """
    statuses = [git_status('stretch4_ros2', gitutil.GIT_BEHIND)]
    with mock.patch.object(gitutil, 'statuses', return_value=statuses):
        items = workspace.check().pending()
    with mock.patch.object(ros_workspace, 'run_command', return_value=True) as run:
        assert workspace.apply(items, print)
    cmds = [c.args[0] for c in run.call_args_list]
    assert cmds[0] == ['git', 'pull', '--ff-only']
    assert cmds[1] == ['git', 'submodule', 'update', '--init', '--recursive']
    assert cmds[2] == ['git', 'clone', '--branch', 'main', '--recurse-submodules', 'https://example.com/other_repo',
                       os.path.join(workspace.src, 'other_repo')]
    assert cmds[3][:2] == ['bash', '-c'] and 'rosdep install' in cmds[3][2] and 'colcon build' in cmds[3][2]
    assert len(cmds) == 4


def test_apply_does_not_rebuild_after_failed_pull(workspace: RosWorkspaceUpdater) -> None:
    """
    If a repo fails to update, the workspace is not rebuilt and apply reports failure.

    Args:
        workspace: The workspace fixture.

    Returns:
        None.
    """
    with mock.patch.object(gitutil, 'statuses', return_value=[git_status('stretch4_ros2', gitutil.GIT_BEHIND),
                                                              git_status('other_repo', gitutil.GIT_OK)]):
        items = workspace.check().pending()
    with mock.patch.object(ros_workspace, 'run_command', return_value=False) as run:
        assert not workspace.apply(items, print)
    assert not any('colcon' in ' '.join(c.args[0]) for c in run.call_args_list)
