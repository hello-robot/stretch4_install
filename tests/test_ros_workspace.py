"""Tests of stretch_update_ros_workspace, with git, rosdep and colcon replaced by fakes."""

import os
import shutil
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from stretch4_install.updaters import gitutil, python_packages, ros_workspace, tag_undo
from stretch4_install.updaters.base import (
    EXIT_FAILED,
    EXIT_UP_TO_DATE,
    EXIT_UPDATES,
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_OPTIONAL,
    STATUS_UPDATE,
    UpdateItem,
)
from stretch4_install.updaters.ros_workspace import (
    GROUP_AVAILABLE_GIT,
    WORKSPACE_KEY,
    RosWorkspaceUpdater,
    is_ros_repo,
    workspace_dir,
)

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


def gh_repo(name: str, topics: list[str] | None = None) -> dict:
    """
    Build a github_repos() entry.

    Args:
        name: Repo name.
        topics: Its GitHub topics.

    Returns:
        The repo dict.
    """
    return {'name': name, 'description': f'{name} description', 'url': f'https://example.com/{name}.git',
            'topics': topics or []}


@pytest.fixture(autouse=True)
def github() -> mock.MagicMock:
    """
    Replace the GitHub listing, so no test reaches the network; it lists nothing unless a test sets it.

    Returns:
        The mock of github_repos.
    """
    with mock.patch.object(python_packages, 'github_repos', return_value=[]) as gh:
        yield gh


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


@pytest.mark.parametrize('name, topics, ros', [
    ('stretch4_ros2', [], True),
    ('stretch4_ros2_extras', [], True),
    ('stretch4_ros', [], True),
    ('stretch4_web_teleop', [], True),       # In the .repos file
    ('stretch4_nav', ['ros2'], True),
    ('stretch4_body', [], False),
    ('stretch4_rosetta', [], False),
    ('stretch4_macros', [], False),
])
def test_is_ros_repo_by_name(name: str, topics: list[str], ros: bool) -> None:
    """
    Without a package.xml lookup, ROS 2 repos are told apart by the .repos file, a ros or ros2 part of
    their name, or a GitHub topic.

    Args:
        name: Repo name.
        topics: Its GitHub topics.
        ros: Whether it is a ROS 2 repo.

    Returns:
        None.
    """
    assert is_ros_repo(gh_repo(name, topics), {'stretch4_web_teleop'}) == ros


@pytest.mark.parametrize('name, ros_packages, ros', [
    ('stretch4_rtabmap', True, True),           # Found by its package.xml, whatever its name
    ('stretch4_ros2_docs', False, False),       # No package.xml: not ROS, despite its name
    ('stretch4_web_teleop', False, True),       # The .repos file wins
])
def test_is_ros_repo_by_package_xml(name: str, ros_packages: bool, ros: bool) -> None:
    """
    A known package.xml answer decides, except for repos in the .repos file.

    Args:
        name: Repo name.
        ros_packages: Whether it has a package.xml.
        ros: Whether it is a ROS 2 repo.

    Returns:
        None.
    """
    assert is_ros_repo(dict(gh_repo(name), ros_packages=ros_packages), {'stretch4_web_teleop'}) == ros


def test_ros_repos_on_github_clone_into_src(workspace: RosWorkspaceUpdater, github: mock.MagicMock) -> None:
    """
    ROS 2 repos on GitHub that the workspace lacks are optional clones into src, followed by a rebuild;
    repos in the workspace or the .repos file, and non-ROS repos, aren't offered.

    Args:
        workspace: The workspace fixture.
        github: The GitHub listing mock.

    Returns:
        None.
    """
    github.return_value = [gh_repo('stretch4_ros2'), gh_repo('stretch4_ros2_extras'), gh_repo('stretch4_body'),
                           gh_repo('stretch4_present_ros2')]
    statuses = [git_status('stretch4_ros2', gitutil.GIT_OK), git_status('stretch4_present_ros2', gitutil.GIT_OK)]
    with mock.patch.object(gitutil, 'statuses', return_value=statuses):
        result = workspace.check()
    available = [i for i in result.items if i.group == GROUP_AVAILABLE_GIT]
    assert [(i.key, i.status, i.action) for i in available] == \
        [('clone:stretch4_ros2_extras', STATUS_OPTIONAL, 'Clone')]
    assert not any(i.key in ('clone:stretch4_ros2_extras',) for i in result.pending())

    with mock.patch.object(ros_workspace, 'run_command', return_value=True) as run:
        assert workspace.apply(available, print)
    cmds = [c.args[0] for c in run.call_args_list]
    assert cmds[0] == ['git', 'clone', '--recurse-submodules', 'https://example.com/stretch4_ros2_extras.git',
                       os.path.join(workspace.src, 'stretch4_ros2_extras')]
    assert 'colcon build' in cmds[1][2] and len(cmds) == 2


def test_check_without_github_warns(workspace: RosWorkspaceUpdater, github: mock.MagicMock) -> None:
    """
    An unreachable GitHub is a warning, not a failed check.

    Args:
        workspace: The workspace fixture.
        github: The GitHub listing mock.

    Returns:
        None.
    """
    github.side_effect = OSError('offline')
    with mock.patch.object(gitutil, 'statuses', return_value=[git_status('stretch4_ros2', gitutil.GIT_OK)]):
        result = workspace.check()
    assert any('GitHub' in w for w in result.warnings)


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


TAG = 'v2026.12.9_1'


def test_create_failure_is_reported(tmp_path: Path) -> None:
    """
    A failed workspace creation makes apply return False, with or without a tag.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    for tag in (None, TAG):
        updater = RosWorkspaceUpdater(ws=str(tmp_path / 'ws'))
        updater.tag = tag
        item = updater.check().items[0]
        with mock.patch.object(ros_workspace, 'run_command', return_value=False):
            assert not updater.apply([item], print)


def tag_check(workspace: RosWorkspaceUpdater, statuses: list[dict], tag_sha: tuple[bool, str], head: str):
    """
    Run a check against release TAG.

    Args:
        workspace: The workspace fixture.
        statuses: The repo statuses gitutil.statuses returns.
        tag_sha: What looking the tag up on stretch4_ros2's remote returns.
        head: The commit every present repo has checked out.

    Returns:
        The check result.
    """
    workspace.tag = TAG
    with mock.patch.object(gitutil, 'statuses', return_value=statuses), \
            mock.patch.object(ros_workspace, 'remote_tag_sha', return_value=tag_sha) as lookup, \
            mock.patch.object(gitutil, 'git', return_value=(True, head)):
        result = workspace.check()
    # Only the hello-robot repo is looked up; other_repo isn't tagged
    assert [c.args for c in lookup.call_args_list] == [('https://github.com/hello-robot/stretch4_ros2', TAG)]
    return result


def test_tag_check_moves_hello_robot_repos_only(workspace: RosWorkspaceUpdater) -> None:
    """
    With a tag, hello-robot repos not at it are checked out; other repos, and repos the .repos file
    doesn't list, are left as they are.

    Args:
        workspace: The workspace fixture.

    Returns:
        None.
    """
    statuses = [git_status('stretch4_ros2', gitutil.GIT_OK), git_status('other_repo', gitutil.GIT_OK),
                git_status('my_package', gitutil.GIT_OK)]
    items = {i.key: i for i in tag_check(workspace, statuses, (True, 'tagsha'), 'oldsha').items}
    assert (items['stretch4_ros2'].status, items['stretch4_ros2'].action) == (STATUS_UPDATE, 'Checkout')
    assert items['stretch4_ros2'].available == TAG
    assert items['other_repo'].status == STATUS_INFO and not items['other_repo'].action
    assert items['my_package'].status == STATUS_INFO and not items['my_package'].action

    result = tag_check(workspace, statuses, (True, 'tagsha'), 'tagsha')
    assert result.exit_code() == EXIT_UP_TO_DATE


def test_tag_check_clones_missing_repos(workspace: RosWorkspaceUpdater) -> None:
    """
    A missing hello-robot repo is cloned at the tag, and a missing third-party repo at its .repos branch.

    Args:
        workspace: The workspace fixture.

    Returns:
        None.
    """
    items = {i.key: i for i in tag_check(workspace, [], (True, 'tagsha'), '').items}
    assert (items['stretch4_ros2'].action, items['stretch4_ros2'].available) == ('Clone', TAG)
    assert (items['other_repo'].action, items['other_repo'].available) == ('Clone', 'main')


@pytest.mark.parametrize('tag_sha, complete', [((True, ''), True), ((False, ''), False)])
def test_tag_check_without_the_tag(workspace: RosWorkspaceUpdater, tag_sha: tuple[bool, str],
                                   complete: bool) -> None:
    """
    A repo without the tag, or whose remote can't be reached, is a problem rather than an update.

    Args:
        workspace: The workspace fixture.
        tag_sha: What looking the tag up returns.
        complete: Whether the check should still count as complete.

    Returns:
        None.
    """
    result = tag_check(workspace, [git_status('stretch4_ros2', gitutil.GIT_OK)], tag_sha, 'oldsha')
    item = next(i for i in result.items if i.key == 'stretch4_ros2')
    assert item.status == STATUS_ERROR and not item.action
    assert result.complete == complete
    assert result.exit_code() == EXIT_FAILED


def test_tag_apply_fetches_checks_out_and_rebuilds(workspace: RosWorkspaceUpdater) -> None:
    """
    Applying a tag fetches and checks it out in each tagged repo, clones missing repos, then rebuilds.

    Args:
        workspace: The workspace fixture.

    Returns:
        None.
    """
    items = tag_check(workspace, [git_status('stretch4_ros2', gitutil.GIT_OK)], (True, 'tagsha'), 'oldsha').pending()
    with mock.patch.object(ros_workspace, 'run_command', return_value=True) as run:
        assert workspace.apply(items, print)
    cmds = [c.args[0] for c in run.call_args_list]
    assert cmds[0] == ['git', 'fetch', 'origin', 'tag', TAG, '--no-tags']
    assert cmds[1] == ['git', '-c', 'advice.detachedHead=false', 'checkout', TAG]
    assert cmds[2] == ['git', 'submodule', 'update', '--init', '--recursive']
    assert run.call_args_list[1].kwargs['cwd'] == os.path.join(workspace.src, 'stretch4_ros2')
    assert cmds[3] == ['git', 'clone', '--recurse-submodules', '--branch', 'main', 'https://example.com/other_repo',
                       os.path.join(workspace.src, 'other_repo')]
    assert 'colcon build' in cmds[4][2]


def test_release_checkout_goes_back_to_branch(workspace: RosWorkspaceUpdater) -> None:
    """
    Without a tag, a repo left at a release tag is checked out on its .repos branch, pulled and rebuilt.

    Args:
        workspace: The workspace fixture.

    Returns:
        None.
    """
    statuses = [git_status('stretch4_ros2', gitutil.GIT_DETACHED), git_status('other_repo', gitutil.GIT_OK)]
    with mock.patch.object(gitutil, 'statuses', return_value=statuses), \
            mock.patch.object(ros_workspace, 'release_tag_at_head', return_value=TAG):
        items = workspace.check().pending()
    assert [(i.key, i.action, i.available) for i in items] == [('stretch4_ros2', 'Checkout', 'jazzy')]
    with mock.patch.object(ros_workspace, 'run_command', return_value=True) as run:
        assert workspace.apply(items, print)
    cmds = [c.args[0] for c in run.call_args_list]
    assert cmds[:3] == [['git', 'checkout', 'jazzy'], ['git', 'pull', '--ff-only'],
                        ['git', 'submodule', 'update', '--init', '--recursive']]
    assert 'colcon build' in cmds[3][2]


def test_undo_tag_returns_repos_and_rebuilds(workspace: RosWorkspaceUpdater) -> None:
    """
    --undo_tag returns a real repo to the branch it was on before the release, then rebuilds. A
    failed rebuild keeps the record, so undoing again retries it; a successful one ends the undo.

    Args:
        workspace: The workspace fixture.

    Returns:
        None.
    """
    def git(repo: str, *args: str) -> str:
        return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def run(cmd: list[str], log: object, cwd: str | None = None, **_: object) -> bool:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, check=False).returncode == 0

    repo, remote = os.path.join(workspace.src, 'stretch4_ros2'), os.path.join(workspace.ws, 'remote')
    os.makedirs(remote)
    git(remote, 'init', '-q', '-b', 'jazzy')
    git(remote, 'commit', '-qm', 'one', '--allow-empty')
    git(remote, 'tag', TAG)
    git(remote, 'commit', '-qm', 'two', '--allow-empty')
    shutil.rmtree(repo, ignore_errors=True)
    git(workspace.ws, 'clone', '-q', '--no-tags', remote, repo)
    git(repo, 'checkout', '-q', '-b', 'feature/mine')

    with mock.patch.object(ros_workspace, 'run_command', side_effect=run), \
            mock.patch.object(tag_undo, 'run_command', side_effect=run), \
            mock.patch.object(workspace, 'rebuild', return_value=True) as rebuild:
        workspace.tag = TAG
        workspace._expected = {'stretch4_ros2': {'url': remote}}
        item = UpdateItem(key='stretch4_ros2', name='stretch4_ros2', status=STATUS_UPDATE, action='Checkout')
        assert workspace.apply([item], print)
        assert git(repo, 'rev-parse', 'HEAD') == git(repo, 'rev-parse', TAG)

        workspace.tag, workspace.undo_tag = None, True
        items = workspace.check().pending()
        assert [(i.key, i.installed, i.available) for i in items] == [('stretch4_ros2', TAG, 'feature/mine')]
        rebuild.return_value = False
        assert not workspace.apply(items, print)
        assert git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'feature/mine'
        rebuild.return_value = True
        assert workspace.apply(workspace.check().pending(), print)
        assert not workspace.check().items
