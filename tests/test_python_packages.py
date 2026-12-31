"""Tests of stretch_update_python_packages, with PyPI, GitHub and pip replaced by fakes."""

import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from stretch4_install.updaters import gitutil, python_packages, tag_undo
from stretch4_install.updaters.base import (
    EXIT_FAILED,
    EXIT_UPDATES,
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_OPTIONAL,
    STATUS_UPDATE,
    UpdateItem,
)
from stretch4_install.updaters.python_packages import (
    GROUP_AVAILABLE_GIT,
    GROUP_AVAILABLE_PIP,
    GROUP_PACKAGES,
    GROUP_REPOS,
    PythonPackagesUpdater,
    clone_package_name,
    is_newer,
    normalize,
    tilde,
)

BODY = 'hello-robot-stretch4-body'
URDF = 'hello-robot-stretch4-urdf'
EXTRA = 'hello-robot-stretch4-extra'


@pytest.mark.parametrize('candidate, installed, newer', [
    ('2026.12.8', '2026.6.25', True),
    ('2026.12.08', '2026.12.8', False),
    ('2026.6.25', '2026.12.8', False),
    ('1.0.0', '1.0.0rc1', True),
])
def test_is_newer(candidate: str, installed: str, newer: bool) -> None:
    """
    Date-based versions compare numerically, not as text.

    Args:
        candidate: The version that may be newer.
        installed: The installed version.
        newer: Whether candidate is newer.

    Returns:
        None.
    """
    assert is_newer(candidate, installed) == newer


def test_normalize() -> None:
    """
    Distribution names normalize as PyPI does.

    Returns:
        None.
    """
    assert normalize('Hello_Robot.Stretch4--Body') == BODY


def run_check(tmp_path: Path, pypi: dict[str, str | None], repos: list[dict] | None = None,
              revisions: dict[str, tuple[str, str]] | None = None, install_clone: Path | None = None,
              defaults: dict[str, str] | None = None):
    """
    Run a check with an editable urdf, an outdated body, and two Stretch 4 repos on GitHub.

    Args:
        tmp_path: Empty folder used as ~/repos.
        pypi: Latest PyPI version per package; missing or None means PyPI has none.
        repos: The repo statuses gitutil.statuses returns.
        revisions: Packages installed from git, as installed_git_revisions() returns them.
        install_clone: The stretch4_install clone, or None for one that doesn't exist.
        defaults: Default branch of each repo path; others have none known.

    Returns:
        A tuple of the updater and its check result.
    """
    installed = {BODY: (BODY, '2026.1.1', None),
                 URDF: (URDF, '2026.1.1', str(tmp_path / 'stretch4_urdf'))}
    github = [{'name': 'stretch4_body', 'description': 'Body', 'url': 'https://example.com/body.git'},
              {'name': 'stretch4_extra', 'description': 'Extra', 'url': 'https://example.com/extra.git'},
              {'name': 'stretch4_install', 'description': 'Install', 'url': 'https://example.com/install.git'},
              {'name': 'stretch4_ros2', 'description': 'ROS 2', 'url': 'https://example.com/ros2.git'},
              {'name': 'stretch4_teleop', 'description': 'Teleop', 'url': 'https://example.com/teleop.git',
               'topics': ['ros2']}]

    def info(name: str) -> dict | None:
        version = pypi.get(name)
        return {'version': version, 'summary': f'{name} summary'} if version else None

    clone = install_clone or tmp_path / 'no_stretch4_install'
    updater = PythonPackagesUpdater(repos_dir=str(tmp_path), install_clone=str(clone))
    with mock.patch.object(python_packages, 'installed_packages', return_value=installed), \
            mock.patch.object(python_packages, 'installed_git_revisions', return_value=revisions or {}), \
            mock.patch.object(python_packages, 'github_repos', return_value=github), \
            mock.patch.object(python_packages, 'pypi_info', side_effect=info), \
            mock.patch.object(gitutil, 'statuses', return_value=repos or []) as statuses, \
            mock.patch.object(gitutil, 'default_branches',
                              side_effect=lambda paths: [(defaults or {}).get(p, '') for p in paths]):
        result = updater.check()
    updater.checked_repo_paths = statuses.call_args.args[0]
    return updater, result


def test_check_classifies_packages(tmp_path: Path) -> None:
    """
    Outdated installs are updates, editable installs are left to git, missing core packages
    are required, and other Stretch 4 packages and repos are optional. ROS 2 repos are left
    to stretch_update_ros_workspace.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    pypi = {name: '2026.1.1' for name in python_packages.CORE_PACKAGES}
    pypi.update({BODY: '2026.3.1', URDF: '2026.9.9', EXTRA: '2026.2.2'})
    _, result = run_check(tmp_path, pypi)
    items = {(i.group, i.key): i for i in result.items}

    body = items[GROUP_PACKAGES, BODY]
    assert (body.status, body.installed, body.available) == (STATUS_UPDATE, '2026.1.1', '2026.3.1')
    assert items[GROUP_PACKAGES, URDF].status == STATUS_INFO      # Editable: never updated from PyPI
    missing = {k for (g, k), i in items.items() if g == GROUP_PACKAGES and i.status == STATUS_MISSING}
    assert missing == {n for n in python_packages.CORE_PACKAGES if n not in (BODY, URDF)}
    assert items[GROUP_AVAILABLE_PIP, EXTRA].status == STATUS_OPTIONAL
    assert {k for g, k in items if g == GROUP_AVAILABLE_GIT} == \
        {'clone:stretch4_body', 'clone:stretch4_extra', 'clone:stretch4_install'}
    assert result.exit_code() == EXIT_UPDATES
    assert {i.key for i in result.pending()} == {BODY} | missing


def test_check_without_pypi_is_incomplete(tmp_path: Path) -> None:
    """
    When PyPI can't be reached, the check says so and exits 1 rather than claiming no updates.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    _, result = run_check(tmp_path, {})
    assert not result.complete
    assert any('PyPI' in w for w in result.warnings)
    assert result.exit_code() == EXIT_FAILED


def test_check_repos(tmp_path: Path) -> None:
    """
    An editable install's row reports its clone and pulls it when behind; the clone isn't listed
    again under the repos, while other repos are.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    repo = {'name': 'stretch4_urdf', 'path': str(tmp_path / 'stretch4_urdf'), 'branch': 'main', 'sha': 'abc1234',
            'dirty': True, 'status': gitutil.GIT_BEHIND, 'detail': '2 commit(s) behind origin/main', 'behind': 2}
    other = dict(repo, name='stretch4_docs', path=str(tmp_path / 'stretch4_docs'), status=gitutil.GIT_OK,
                 detail='', dirty=False)
    (tmp_path / 'stretch4_urdf').mkdir()
    _, result = run_check(tmp_path, {BODY: '2026.1.1'}, repos=[repo, other])
    urdf = next(i for i in result.items if i.name == URDF)
    assert (urdf.key, urdf.group, urdf.status, urdf.action) == \
        ('repo:stretch4_urdf', GROUP_PACKAGES, STATUS_UPDATE, 'Git Pull')
    assert urdf.installed == '2026.1.1 (main)'
    assert 'editable install from' in urdf.detail and '2 commit(s) behind' in urdf.detail
    assert 'uncommitted changes' in urdf.detail
    repos = [(i.key, i.status) for i in result.items if i.group == GROUP_REPOS]
    assert repos == [('repo:stretch4_docs', STATUS_OK)]


@pytest.mark.parametrize('dirty', [False, True])
def test_clone_off_the_default_branch(tmp_path: Path, dirty: bool) -> None:
    """
    A clone on another branch than its remote's default is switched to it without asking; with
    uncommitted changes it is a problem, and left as it is.

    Args:
        tmp_path: Pytest's temporary directory.
        dirty: Whether the clone has uncommitted changes.

    Returns:
        None.
    """
    path = str(tmp_path / 'stretch4_docs')
    (tmp_path / 'stretch4_docs' / '.git').mkdir(parents=True)
    repo = {'name': 'stretch4_docs', 'path': path, 'branch': 'feature/x', 'sha': 'abc1234',
            'dirty': dirty, 'status': gitutil.GIT_NO_UPSTREAM, 'detail': '', 'behind': 0}
    updater, result = run_check(tmp_path, {}, repos=[repo], defaults={path: 'main'})
    item = next(i for i in result.items if i.key == 'repo:stretch4_docs')
    assert 'on feature/x, not the default branch main' in item.detail
    if dirty:
        assert (item.status, item.action) == (STATUS_ERROR, '')
        assert 'uncommitted changes' in item.detail and 'stash' in item.detail
        assert result.exit_code() == EXIT_FAILED
        return
    assert (item.status, item.action, item.available) == (STATUS_UPDATE, 'Switch', 'main')
    assert item in result.pending() and updater.questions([item]) == []
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run, \
            mock.patch.object(gitutil, 'git', return_value=(True, '')):
        assert updater.apply([item], print)
    assert [c.args[0] for c in run.call_args_list] == [
        ['git', 'fetch', 'origin'], ['git', 'checkout', 'main'], ['git', 'pull', '--ff-only']]
    assert all(c.kwargs['cwd'] == path for c in run.call_args_list)


KINEMATICS = 'hello-robot-stretch4-kinematics'


@pytest.mark.parametrize('branch, dirty, status, git_cmds', [
    ('main', False, gitutil.GIT_OK, []),
    ('main', False, gitutil.GIT_BEHIND, [['git', 'pull', '--ff-only']]),
    ('feature/x', False, gitutil.GIT_OK,
     [['git', 'fetch', 'origin'], ['git', 'checkout', 'main'], ['git', 'pull', '--ff-only']]),
    ('feature/x', True, gitutil.GIT_OK, []),
])
def test_missing_required_package_is_installed_from_its_clone(tmp_path: Path, branch: str, dirty: bool,
                                                              status: str, git_cmds: list[list[str]]) -> None:
    """
    A required package that isn't installed, but whose clone is in ~/repos, is one row that
    installs it from the clone (pip install -e), not from PyPI, after switching or pulling the
    clone when it needs it. A clone with uncommitted changes on another branch is installed as it is.

    Args:
        tmp_path: Pytest's temporary directory.
        branch: The clone's branch.
        dirty: Whether it has uncommitted changes.
        status: Its git status.
        git_cmds: The git commands expected before the pip install.

    Returns:
        None.
    """
    path = tmp_path / 'stretch4_kinematics'
    (path / '.git').mkdir(parents=True)
    (path / 'pyproject.toml').write_text(f'[project]\nname = "{KINEMATICS}"\n')
    repo = {'name': 'stretch4_kinematics', 'path': str(path), 'branch': branch, 'sha': 'abc1234',
            'dirty': dirty, 'status': status, 'detail': '', 'behind': 0}
    updater, result = run_check(tmp_path, {KINEMATICS: '2026.1.1'}, repos=[repo], defaults={str(path): 'main'})
    rows = [i for i in result.items if i.name == KINEMATICS or i.key == 'repo:stretch4_kinematics']
    assert len(rows) == 1
    item = rows[0]
    assert (item.key, item.group, item.status, item.action) == \
        ('repo:stretch4_kinematics', GROUP_PACKAGES, STATUS_MISSING, 'Install')
    assert f'pip install -e from {tilde(str(path))}' in item.detail
    assert item.available == ('feature/x' if dirty else 'main')
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run, \
            mock.patch.object(gitutil, 'git', return_value=(True, '')):
        assert updater.apply([item], print)
    assert [c.args[0] for c in run.call_args_list] == \
        git_cmds + [[sys.executable, '-m', 'pip', 'install', '-e', str(path)]]


def test_clone_package_name(tmp_path: Path) -> None:
    """
    A clone's package name is read from pyproject.toml, else setup.py.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    (tmp_path / 'a').mkdir()
    (tmp_path / 'a' / 'pyproject.toml').write_text('[build-system]\nrequires = []\n[project]\nname = "pkg-a"\n')
    (tmp_path / 'b').mkdir()
    (tmp_path / 'b' / 'setup.py').write_text("setup(name='pkg-b', version='1')\n")
    (tmp_path / 'c').mkdir()
    assert clone_package_name(str(tmp_path / 'a')) == 'pkg-a'
    assert clone_package_name(str(tmp_path / 'b')) == 'pkg-b'
    assert clone_package_name(str(tmp_path / 'c')) is None


def test_switching_an_editable_clone_reinstalls_it(tmp_path: Path) -> None:
    """
    An editable install's clone switched to its default branch is reinstalled; a failed checkout stops there.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    path = str(tmp_path / 'stretch4_urdf')
    (tmp_path / 'stretch4_urdf' / '.git').mkdir(parents=True)
    repo = {'name': 'stretch4_urdf', 'path': path, 'branch': 'dev', 'sha': 'abc1234',
            'dirty': False, 'status': gitutil.GIT_OK, 'detail': '', 'behind': 0}
    updater, result = run_check(tmp_path, {}, repos=[repo], defaults={path: 'main'})
    item = next(i for i in result.items if i.name == URDF)
    assert (item.key, item.action) == ('repo:stretch4_urdf', 'Switch')
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run, \
            mock.patch.object(gitutil, 'git', return_value=(True, '')):
        assert updater.apply([item], print)
    assert [c.args[0] for c in run.call_args_list][-1] == [sys.executable, '-m', 'pip', 'install', '-e', path]

    with mock.patch.object(python_packages, 'run_command', side_effect=lambda cmd, *a, **k: cmd[1] != 'checkout') \
            as run, mock.patch.object(gitutil, 'git', return_value=(True, '')):
        assert not updater.apply([item], print)
    assert [c.args[0][1] for c in run.call_args_list] == ['fetch', 'checkout']


def test_changes_made_after_the_check_stop_the_switch(tmp_path: Path) -> None:
    """
    A clone that gained uncommitted changes since the check fails to update, and isn't touched.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    path = str(tmp_path / 'stretch4_docs')
    (tmp_path / 'stretch4_docs' / '.git').mkdir(parents=True)
    repo = {'name': 'stretch4_docs', 'path': path, 'branch': 'feature/x', 'sha': 'abc1234',
            'dirty': False, 'status': gitutil.GIT_OK, 'detail': '', 'behind': 0}
    updater, result = run_check(tmp_path, {}, repos=[repo], defaults={path: 'main'})
    item = next(i for i in result.items if i.key == 'repo:stretch4_docs')
    lines = []
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run, \
            mock.patch.object(gitutil, 'git', return_value=(True, ' M README.md')):
        assert not updater.apply([item], lines.append)
    run.assert_not_called()
    assert any('uncommitted changes' in line for line in lines)


def test_editable_install_rows(tmp_path: Path) -> None:
    """
    An editable install whose clone is current is up to date; one outside a git checkout says it isn't updated.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    repo = {'name': 'stretch4_urdf', 'path': str(tmp_path / 'stretch4_urdf'), 'branch': 'main', 'sha': 'abc1234',
            'dirty': False, 'status': gitutil.GIT_OK, 'detail': '', 'behind': 0}
    (tmp_path / 'stretch4_urdf').mkdir()
    _, result = run_check(tmp_path, {}, repos=[repo])
    urdf = next(i for i in result.items if i.name == URDF)
    assert (urdf.status, urdf.action) == (STATUS_OK, '')

    _, result = run_check(tmp_path, {})
    urdf = next(i for i in result.items if i.name == URDF)
    assert (urdf.key, urdf.status) == (URDF, STATUS_INFO)
    assert 'not a git checkout' in urdf.detail


def test_check_pulls_the_install_clone(tmp_path: Path) -> None:
    """
    The ~/stretch4_install clone is checked and pulled like a repo in ~/repos, named by its path,
    and isn't offered as a clone into ~/repos.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    repos_dir, clone = tmp_path / 'repos', tmp_path / 'stretch4_install'
    repos_dir.mkdir()
    (clone / '.git').mkdir(parents=True)
    repo = {'name': 'stretch4_install', 'path': str(clone), 'branch': 'main', 'sha': 'abc1234',
            'dirty': False, 'status': gitutil.GIT_BEHIND, 'detail': '1 commit(s) behind origin/main', 'behind': 1}
    updater, result = run_check(repos_dir, {INSTALL: '2026.12.8'}, repos=[repo], install_clone=clone)
    assert updater.checked_repo_paths == [str(clone)]
    item = next(i for i in result.items if i.group == GROUP_REPOS)
    assert (item.status, item.action) == (STATUS_UPDATE, 'Git Pull')
    assert not any(i.key == 'clone:stretch4_install' for i in result.items)

    with mock.patch.object(python_packages, 'run_command', return_value=True) as run:
        assert updater.apply([item], print)
    assert run.call_args.args[0] == ['git', 'pull', '--ff-only']
    assert run.call_args.kwargs['cwd'] == str(clone)


def test_install_clone_in_repos_is_checked_once(tmp_path: Path) -> None:
    """
    A stretch4_install clone that is in ~/repos isn't checked a second time.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    clone = tmp_path / 'stretch4_install'
    (clone / '.git').mkdir(parents=True)
    updater, _ = run_check(tmp_path, {}, install_clone=clone)
    assert updater.checked_repo_paths == [str(clone)]


def test_apply_uses_one_pip_call_then_git(tmp_path: Path) -> None:
    """
    Packages install in a single pip run (so their pins resolve together), then repos are pulled and cloned.
    The editable install of a pulled repo is reinstalled from it; a clone isn't pip installed unless asked.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    repo = {'name': 'stretch4_urdf', 'path': str(tmp_path / 'stretch4_urdf'), 'branch': 'main', 'sha': 'abc',
            'dirty': False, 'status': gitutil.GIT_UPDATE, 'detail': '', 'behind': 0}
    updater, result = run_check(tmp_path, {BODY: '2026.3.1', EXTRA: '2026.2.2'}, repos=[repo])
    wanted = {BODY, EXTRA, 'repo:stretch4_urdf', 'clone:stretch4_extra'}
    items = [i for i in result.items if i.key in wanted]

    with mock.patch.object(python_packages, 'run_command', return_value=True) as run:
        assert updater.apply(items, print)
    calls = [c.args[0] for c in run.call_args_list]
    assert calls[0][:5] == [sys.executable, '-m', 'pip', 'install', '--upgrade']
    assert sorted(calls[0][5:]) == sorted([BODY, EXTRA])
    assert calls[1] == ['git', 'pull', '--ff-only']
    assert run.call_args_list[1].kwargs['cwd'] == str(tmp_path / 'stretch4_urdf')
    assert calls[2] == [sys.executable, '-m', 'pip', 'install', '-e', str(tmp_path / 'stretch4_urdf')]
    assert calls[3] == ['git', 'clone', 'https://example.com/extra.git', str(tmp_path / 'stretch4_extra')]
    assert len(calls) == 4
    assert run.call_args_list[0].kwargs['env']['PIP_BREAK_SYSTEM_PACKAGES'] == '1'


def test_editable_clone_outside_repos_is_pulled(tmp_path: Path) -> None:
    """
    The clone an editable install runs from is checked even outside ~/repos, and found from a
    source folder below its top folder.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    repos_dir, clone = tmp_path / 'repos', tmp_path / 'src' / 'stretch4_urdf'
    repos_dir.mkdir()
    (clone / '.git').mkdir(parents=True)
    (clone / 'python').mkdir()
    repo = {'name': 'stretch4_urdf', 'path': str(clone), 'branch': 'main', 'sha': 'abc1234',
            'dirty': False, 'status': gitutil.GIT_BEHIND, 'detail': '1 commit(s) behind origin/main', 'behind': 1}
    installed = {URDF: (URDF, '2026.1.1', str(clone / 'python'))}
    updater = PythonPackagesUpdater(repos_dir=str(repos_dir), install_clone=str(tmp_path / 'none'))
    with mock.patch.object(python_packages, 'installed_packages', return_value=installed), \
            mock.patch.object(python_packages, 'installed_git_revisions', return_value={}), \
            mock.patch.object(python_packages, 'github_repos', return_value=[]), \
            mock.patch.object(python_packages, 'pypi_info', return_value=None), \
            mock.patch.object(gitutil, 'git', return_value=(True, str(clone))), \
            mock.patch.object(gitutil, 'statuses', return_value=[repo]) as statuses:
        result = updater.check()
    assert statuses.call_args.args[0] == [str(clone)]
    item = next(i for i in result.items if i.name == URDF)
    assert (item.key, item.status, item.action) == (f'repo:{tilde(str(clone))}', STATUS_UPDATE, 'Git Pull')
    assert not any(i.group == GROUP_REPOS for i in result.items)

    with mock.patch.object(python_packages, 'run_command', return_value=True) as run:
        assert updater.apply([item], print)
    calls = [c.args[0] for c in run.call_args_list]
    assert calls == [['git', 'pull', '--ff-only'],
                     [sys.executable, '-m', 'pip', 'install', '-e', str(clone / 'python')]]


@pytest.mark.parametrize('answer, has_package, pip_installed', [
    (True, True, True),
    (False, True, False),
    (True, False, False),
])
def test_clone_asks_to_pip_install(tmp_path: Path, answer: bool, has_package: bool, pip_installed: bool) -> None:
    """
    Cloning asks whether to pip install the clone, defaulting to yes, and does so (editable)
    only when told to and it has a package.

    Args:
        tmp_path: Pytest's temporary directory.
        answer: The answer to the question.
        has_package: Whether the clone has a pyproject.toml.
        pip_installed: Whether pip should run.

    Returns:
        None.
    """
    updater, result = run_check(tmp_path, {})
    item = next(i for i in result.items if i.key == 'clone:stretch4_extra')
    assert updater.questions([item]) == [('pip:clone:stretch4_extra', mock.ANY, True)]
    updater.answers = {'pip:clone:stretch4_extra': answer}
    dest = tmp_path / 'stretch4_extra'

    def fake_run(cmd: list[str], log, **kw) -> bool:
        if cmd[:2] == ['git', 'clone']:
            dest.mkdir()
            if has_package:
                (dest / 'pyproject.toml').write_text('')
        return True
    with mock.patch.object(python_packages, 'run_command', side_effect=fake_run) as run:
        assert updater.apply([item], print)
    pip = [sys.executable, '-m', 'pip', 'install', '-e', str(dest)]
    assert (pip in [c.args[0] for c in run.call_args_list]) == pip_installed


def test_mark_ros_repos_caches_until_pushed(tmp_path: Path) -> None:
    """
    Which repos have a package.xml is asked of GitHub once per push, and unknown when it can't be asked.

    Args:
        tmp_path: Pytest's temporary directory, used as $XDG_CACHE_HOME.

    Returns:
        None.
    """
    def tree(url: str) -> dict:
        if '/stretch4_down/' in url:
            raise OSError('rate limited')
        paths = ['src/pkg/package.xml'] if '/stretch4_rtabmap/' in url else ['pyproject.toml']
        return {'tree': [{'path': p} for p in paths]}

    def repos(pushed: str) -> list[dict]:
        return [{'name': n, 'branch': 'main', 'pushed_at': pushed}
                for n in ('stretch4_rtabmap', 'stretch4_body', 'stretch4_down')]

    with mock.patch.dict('os.environ', {'XDG_CACHE_HOME': str(tmp_path)}), \
            mock.patch.object(python_packages, '_get_json', side_effect=tree) as get:
        first = repos('t1')
        python_packages.mark_ros_repos(first)
        assert [r['ros_packages'] for r in first] == [True, False, None]
        assert get.call_count == 3

        get.reset_mock()
        again = repos('t1')
        python_packages.mark_ros_repos(again)
        assert [r['ros_packages'] for r in again] == [True, False, None]
        assert get.call_count == 1                    # Only the repo still unknown

        get.reset_mock()
        pushed = repos('t2')
        python_packages.mark_ros_repos(pushed)
        assert get.call_count == 3


def test_apply_reports_failure(tmp_path: Path) -> None:
    """
    A failed pip install makes apply return False.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    updater = PythonPackagesUpdater(repos_dir=str(tmp_path))
    item = UpdateItem(key=BODY, name=BODY, status=STATUS_UPDATE, group=GROUP_PACKAGES, action='Install')
    with mock.patch.object(python_packages, 'run_command', return_value=False):
        assert not updater.apply([item], print)


TAG = 'v2026.12.9_1'
INSTALL = 'hello-robot-stretch4-install'
TRAY = 'hello-robot-stretch4-tray'
KINEMATICS = 'hello-robot-stretch4-kinematics'


def test_release_install_goes_back_to_pypi(tmp_path: Path) -> None:
    """
    A package built from a release tag is reinstalled from PyPI, even at the same version string,
    which pip would otherwise keep.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    updater, result = run_check(tmp_path, {BODY: '2026.1.1'}, revisions={BODY: (TAG, 'abc')})
    body = next(i for i in result.items if i.key == BODY)
    assert (body.status, body.action, body.available) == (STATUS_UPDATE, 'Install', '2026.1.1')
    assert TAG in body.detail

    with mock.patch.object(python_packages, 'run_command', return_value=True) as run:
        assert updater.apply([body], print)
    calls = [c.args[0] for c in run.call_args_list]
    assert calls[0] == [sys.executable, '-m', 'pip', 'install', '--force-reinstall', '--no-deps', BODY]
    assert calls[1] == [sys.executable, '-m', 'pip', 'install', '--upgrade', BODY]


def run_tag_check(tmp_path: Path, tag_shas: dict[str, tuple[bool, str]]):
    """
    Check against release TAG with an outdated body, an editable urdf, and stretch4_install already at TAG.

    Args:
        tmp_path: Pytest's temporary directory.
        tag_shas: What looking up the tag returns per repo name; others have it at 'tagsha'.

    Returns:
        A tuple of the updater and its check result.
    """
    installed = {BODY: (BODY, '2026.1.1', None), URDF: (URDF, '2026.1.1', str(tmp_path / 'stretch4_urdf')),
                 INSTALL: (INSTALL, '2026.12.8', None)}
    updater = PythonPackagesUpdater(repos_dir=str(tmp_path), install_clone=str(tmp_path / 'none'))
    updater.tag = TAG
    with mock.patch.object(python_packages, 'installed_packages', return_value=installed), \
            mock.patch.object(python_packages, 'installed_git_revisions', return_value={INSTALL: (TAG, 'tagsha')}), \
            mock.patch.object(python_packages, 'remote_tag_sha',
                              side_effect=lambda url, tag: tag_shas.get(url.rsplit('/', 1)[1], (True, 'tagsha'))), \
            mock.patch.object(python_packages, 'pypi_info') as pypi, \
            mock.patch.object(gitutil, 'statuses') as statuses:
        result = updater.check()
    pypi.assert_not_called()
    statuses.assert_not_called()
    return updater, result


def test_tag_check_classifies_core_packages(tmp_path: Path) -> None:
    """
    With a tag, each core package is compared with the release: an editable install that isn't in
    a git checkout is left alone, and a repo without the tag, or unreachable, is a problem.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    _, result = run_tag_check(tmp_path, {'stretch4_tray': (True, ''), 'stretch4_kinematics': (False, '')})
    items = {i.key: i for i in result.items}
    assert set(items) == set(python_packages.CORE_PACKAGES)
    assert (items[BODY].status, items[BODY].action, items[BODY].available) == (STATUS_UPDATE, 'Install', TAG)
    assert items[URDF].status == STATUS_INFO and not items[URDF].action
    assert items[INSTALL].status == STATUS_OK
    assert items[TRAY].status == STATUS_ERROR and 'no tag' in items[TRAY].detail
    assert items[KINEMATICS].status == STATUS_ERROR
    assert items['hello-robot-stretch4-pyhesai-wrapper'].status == STATUS_MISSING
    assert not result.complete


def test_tag_apply_builds_from_the_tag(tmp_path: Path) -> None:
    """
    Applying a tag force-reinstalls the packages from it without dependencies, then installs them by
    name to add any new dependency.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    updater, result = run_tag_check(tmp_path, {})
    items = [i for i in result.pending() if i.key in (BODY, INSTALL, TRAY)]
    assert [i.key for i in items] == [BODY, TRAY]
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run:
        assert updater.apply(items, print)
    calls = [c.args[0] for c in run.call_args_list]
    assert calls[0] == [sys.executable, '-m', 'pip', 'install', '--force-reinstall', '--no-deps',
                        f'{BODY} @ git+https://github.com/hello-robot/stretch4_body@{TAG}',
                        f'{TRAY} @ git+https://github.com/hello-robot/stretch4_tray@{TAG}']
    assert calls[1] == [sys.executable, '-m', 'pip', 'install', BODY, TRAY]
    assert any('compiled' in n for n in updater.install_notes(items))

    with mock.patch.object(python_packages, 'run_command', return_value=False) as run:
        assert not updater.apply(items, print)
    assert run.call_count == 1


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


def make_clone(tmp_path: Path, repo: str, package: str) -> tuple[Path, str]:
    """
    Clone a package's repo whose remote has release TAG one commit behind main, and not fetched yet.

    Args:
        tmp_path: Pytest's temporary directory; the clone goes in its repos folder.
        repo: The repo name.
        package: The pip package its pyproject.toml names.

    Returns:
        A tuple of the clone and the commit the tag points at.
    """
    remote, clone = tmp_path / 'remotes' / repo, tmp_path / 'repos' / repo
    remote.mkdir(parents=True)
    git(remote, 'init', '-q', '-b', 'main')
    (remote / 'pyproject.toml').write_text(f'[project]\nname = "{package}"\n')
    git(remote, 'add', '.')
    git(remote, 'commit', '-qm', 'release')
    sha = git(remote, 'rev-parse', 'HEAD')
    (remote / 'new.txt').write_text('new')
    git(remote, 'add', '.')
    git(remote, 'commit', '-qm', 'after the release')
    clone.parent.mkdir(exist_ok=True)
    git(tmp_path, 'clone', '-q', str(remote), str(clone))
    git(remote, 'tag', TAG, sha)
    return clone, sha


def run_clone_tag_check(tmp_path: Path, installed: dict[str, tuple[str, str, str | None]], shas: dict[str, str],
                        origin_org: str = 'hello-robot'):
    """
    Check against release TAG with clones made by make_clone().

    Args:
        tmp_path: Pytest's temporary directory.
        installed: The installed packages, as installed_packages() returns them.
        shas: The commit the tag points at per repo name.
        origin_org: The GitHub organization the clones' origin is taken to be in.

    Returns:
        A tuple of the updater and the check's items by key.
    """
    updater = PythonPackagesUpdater(repos_dir=str(tmp_path / 'repos'), install_clone=str(tmp_path / 'none'))
    updater.tag = TAG
    with mock.patch.object(python_packages, 'installed_packages', return_value=installed), \
            mock.patch.object(python_packages, 'installed_git_revisions', return_value={}), \
            mock.patch.object(python_packages, 'org_repo_name', side_effect=lambda url: (
                url.rsplit('/', 1)[1] if origin_org == 'hello-robot' else None)), \
            mock.patch.object(python_packages, 'remote_tag_sha',
                              side_effect=lambda url, tag: (True, shas.get(url.rsplit('/', 1)[1], 'tagsha'))):
        return updater, {i.key: i for i in updater.check().items}


def run_git_only(pip_ok: bool = True):
    """
    Stand in for run_command that runs git for real and only records pip.

    Args:
        pip_ok: Whether the pip commands succeed.

    Returns:
        A Mock to patch over run_command.
    """
    def run(cmd: list[str], log: object, cwd: str | None = None, **_: object) -> bool:
        if cmd[0] == 'git':
            return subprocess.run(cmd, cwd=cwd, capture_output=True, check=False).returncode == 0
        return pip_ok
    return mock.Mock(side_effect=run)


def test_tag_checks_out_clones_and_installs_them_editable(tmp_path: Path) -> None:
    """
    With a tag, the clone of an editable install, and one in ~/repos whose package was installed
    from PyPI, are both checked out at the tag, then pip installed together with -e. A package
    without a clone is still built from GitHub. Checking again finds them up to date.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    urdf, urdf_sha = make_clone(tmp_path, 'stretch4_urdf', URDF)
    kinematics, kinematics_sha = make_clone(tmp_path, 'stretch4_kinematics', KINEMATICS)
    shas = {'stretch4_urdf': urdf_sha, 'stretch4_kinematics': kinematics_sha}
    installed = {URDF: (URDF, '2026.1.1', str(urdf)), KINEMATICS: (KINEMATICS, '2026.1.1', None),
                 BODY: (BODY, '2026.1.1', None)}
    updater, items = run_clone_tag_check(tmp_path, installed, shas)
    assert (items[URDF].status, items[URDF].installed) == (STATUS_UPDATE, '2026.1.1 (main)')
    assert f'check out {TAG}' in items[URDF].detail and 'pip install -e' in items[URDF].detail
    assert items[KINEMATICS].status == STATUS_UPDATE

    chosen = [items[BODY], items[URDF], items[KINEMATICS]]
    assert any('detached HEAD' in n for n in updater.install_notes(chosen))
    assert not any('detached HEAD' in n for n in updater.install_notes([items[BODY]]))
    with mock.patch.object(python_packages, 'run_command', run_git_only()) as run:
        assert updater.apply(chosen, print)
    assert git(urdf, 'rev-parse', 'HEAD') == urdf_sha and git(kinematics, 'rev-parse', 'HEAD') == kinematics_sha
    pip = [c.args[0][3:] for c in run.call_args_list if c.args[0][0] == sys.executable]
    assert pip == [['install', '--force-reinstall', '--no-deps',
                    f'{BODY} @ git+https://github.com/hello-robot/stretch4_body@{TAG}'],
                   ['install', BODY, '-e', str(urdf), '-e', str(kinematics)]]

    installed[KINEMATICS] = (KINEMATICS, '2026.1.1', str(kinematics))
    _, items = run_clone_tag_check(tmp_path, installed, shas)
    assert items[URDF].status == items[KINEMATICS].status == STATUS_OK


def test_tag_install_failure_returns_the_clones(tmp_path: Path) -> None:
    """
    When pip fails, the clones go back to their branch, so the next check doesn't take the release
    for installed.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    urdf, sha = make_clone(tmp_path, 'stretch4_urdf', URDF)
    updater, items = run_clone_tag_check(tmp_path, {URDF: (URDF, '2026.1.1', str(urdf))}, {'stretch4_urdf': sha})
    with mock.patch.object(python_packages, 'run_command', run_git_only(pip_ok=False)):
        assert not updater.apply([items[URDF]], print)
    assert git(urdf, 'rev-parse', '--abbrev-ref', 'HEAD') == 'main'


def test_tag_leaves_a_clone_with_uncommitted_changes(tmp_path: Path) -> None:
    """
    A clone with uncommitted changes is a problem and isn't checked out, also when they were made
    after the check.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    urdf, sha = make_clone(tmp_path, 'stretch4_urdf', URDF)
    installed = {URDF: (URDF, '2026.1.1', str(urdf))}
    updater, before = run_clone_tag_check(tmp_path, installed, {'stretch4_urdf': sha})
    (urdf / 'new.txt').write_text('mine')
    _, items = run_clone_tag_check(tmp_path, installed, {'stretch4_urdf': sha})
    assert (items[URDF].status, items[URDF].action) == (STATUS_ERROR, '')
    assert 'uncommitted changes' in items[URDF].detail

    with mock.patch.object(python_packages, 'run_command') as run:
        assert not updater.apply([before[URDF]], print)
    run.assert_not_called()
    assert git(urdf, 'rev-parse', '--abbrev-ref', 'HEAD') == 'main' and (urdf / 'new.txt').read_text() == 'mine'


def test_tag_rebuilds_a_stale_build_of_the_release(tmp_path: Path) -> None:
    """
    A clone already at the tag whose install was built from another commit (stretch4_body names it
    in its version) is reinstalled without a checkout; one built from the tag is up to date.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    body, sha = make_clone(tmp_path, 'stretch4_body', BODY)
    git(body, 'reset', '-q', '--hard', sha)
    shas = {'stretch4_body': sha}
    _, items = run_clone_tag_check(tmp_path, {BODY: (BODY, f'2026.1.1+{sha[:7]}', str(body))}, shas)
    assert items[BODY].status == STATUS_OK

    other = 'b' * 7 if not sha.startswith('b' * 7) else 'c' * 7
    updater, items = run_clone_tag_check(tmp_path, {BODY: (BODY, f'2026.1.1+{other}', str(body))}, shas)
    assert items[BODY].status == STATUS_UPDATE
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run:
        assert updater.apply([items[BODY]], print)
    assert [c.args[0] for c in run.call_args_list] == [[sys.executable, '-m', 'pip', 'install', '-e', str(body)]]


def test_tag_ignores_a_fork_in_repos(tmp_path: Path) -> None:
    """
    A clone in ~/repos that isn't of hello-robot's repo isn't used: the package is built from GitHub.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    _, sha = make_clone(tmp_path, 'stretch4_urdf', URDF)
    updater, items = run_clone_tag_check(tmp_path, {}, {'stretch4_urdf': sha}, origin_org='someone')
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run:
        assert updater.apply([items[URDF]], print)
    assert '--force-reinstall' in run.call_args_list[0].args[0] and not any(
        '-e' in c.args[0] for c in run.call_args_list)


def run_undo(updater: PythonPackagesUpdater, installed: dict[str, tuple[str, str, str | None]], pip_ok: bool = True):
    """
    Check with --undo_tag and restore everything it offers, running git for real.

    Args:
        updater: An updater for the same folders as the one that installed the release.
        installed: The installed packages, as installed_packages() returns them.
        pip_ok: Whether pip succeeds.

    Returns:
        A tuple of the items found by key, what apply() returned (None if there was nothing to
        restore), and pip's arguments.
    """
    updater.tag, updater.undo_tag = None, True
    run = run_git_only(pip_ok)
    with mock.patch.object(python_packages, 'installed_packages', return_value=installed), \
            mock.patch.object(python_packages, 'installed_git_revisions', return_value={}), \
            mock.patch.object(python_packages, 'run_command', run), \
            mock.patch.object(tag_undo, 'run_command', run):
        result = updater.check()
        ok = updater.apply(result.pending(), print) if result.pending() else None
    return ({i.key: i for i in result.items}, ok,
            [c.args[0][4:] for c in run.call_args_list if c.args[0][0] == sys.executable])


def install_tag(tmp_path: Path, installed: dict[str, tuple[str, str, str | None]], shas: dict[str, str],
                pip_ok: bool = True) -> PythonPackagesUpdater:
    """
    Install release TAG from the clones made by make_clone(), running git for real.

    Args:
        tmp_path: Pytest's temporary directory.
        installed: The installed packages, as installed_packages() returns them.
        shas: The commit the tag points at per repo name.
        pip_ok: Whether pip succeeds, which the install's result has to match.

    Returns:
        The updater.
    """
    updater, items = run_clone_tag_check(tmp_path, installed, shas)
    chosen = [items[p] for p in installed]
    with mock.patch.object(python_packages, 'run_command', run_git_only(pip_ok)):
        assert updater.apply(chosen, print) == pip_ok
    return updater


def test_undo_tag_returns_clones_and_reinstalls_them(tmp_path: Path) -> None:
    """
    --undo_tag checks out the branch, or the commit of a detached HEAD, each clone was on before
    the release, and reinstalls both from their clones. After that there is nothing left to undo.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    urdf, urdf_sha = make_clone(tmp_path, 'stretch4_urdf', URDF)
    tray, tray_sha = make_clone(tmp_path, 'stretch4_tray', TRAY)
    git(urdf, 'checkout', '-q', '-b', 'feature/mine')
    git(tray, 'checkout', '-q', '--detach')
    before = git(tray, 'rev-parse', 'HEAD')
    installed = {URDF: (URDF, '2026.1.1', str(urdf)), TRAY: (TRAY, '2026.1.1', str(tray))}
    updater = install_tag(tmp_path, installed, {'stretch4_urdf': urdf_sha, 'stretch4_tray': tray_sha})
    assert git(urdf, 'rev-parse', 'HEAD') == urdf_sha and git(tray, 'rev-parse', 'HEAD') == tray_sha

    items, ok, pip = run_undo(updater, installed)
    assert ok
    assert (items[URDF].action, items[URDF].available) == ('Restore', 'feature/mine')
    assert items[TRAY].available == before[:7]
    assert git(urdf, 'rev-parse', '--abbrev-ref', 'HEAD') == 'feature/mine'
    assert git(tray, 'rev-parse', 'HEAD') == before
    assert pip == [['-e', str(urdf), '-e', str(tray)]]
    assert run_undo(updater, installed) == ({}, None, [])


def test_undo_tag_retries_a_failed_reinstall(tmp_path: Path) -> None:
    """
    When pip fails after the clone was returned, undoing again reinstalls the package.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    urdf, sha = make_clone(tmp_path, 'stretch4_urdf', URDF)
    installed = {URDF: (URDF, '2026.1.1', str(urdf))}
    updater = install_tag(tmp_path, installed, {'stretch4_urdf': sha})
    assert run_undo(updater, installed, pip_ok=False)[1] is False
    assert git(urdf, 'rev-parse', '--abbrev-ref', 'HEAD') == 'main'
    items, ok, pip = run_undo(updater, installed)
    assert ok and 'already back on main' in items[URDF].detail and pip == [['-e', str(urdf)]]


def test_failed_tag_install_leaves_nothing_to_undo(tmp_path: Path) -> None:
    """
    A release whose install failed already returned its clones, so --undo_tag has nothing to do.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    urdf, sha = make_clone(tmp_path, 'stretch4_urdf', URDF)
    installed = {URDF: (URDF, '2026.1.1', str(urdf))}
    updater = install_tag(tmp_path, installed, {'stretch4_urdf': sha}, pip_ok=False)
    assert run_undo(updater, installed) == ({}, None, [])


def test_updating_to_the_latest_ends_the_undo(tmp_path: Path) -> None:
    """
    Once a normal update has moved a clone off the release, --undo_tag no longer offers it.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    urdf, sha = make_clone(tmp_path, 'stretch4_urdf', URDF)
    installed = {URDF: (URDF, '2026.1.1', str(urdf))}
    updater = install_tag(tmp_path, installed, {'stretch4_urdf': sha})
    updater.tag = None
    with mock.patch.object(python_packages, 'installed_packages', return_value=installed), \
            mock.patch.object(python_packages, 'installed_git_revisions', return_value={}), \
            mock.patch.object(python_packages, 'github_repos', return_value=[]), \
            mock.patch.object(python_packages, 'pypi_info', return_value={'version': '2026.1.1', 'summary': ''}), \
            mock.patch.object(python_packages, 'run_command', run_git_only()):
        item = next(i for i in updater.check().items if i.name == URDF)
        assert item.action == 'Switch'
        assert updater.apply([item], print)
    assert git(urdf, 'rev-parse', '--abbrev-ref', 'HEAD') == 'main'
    assert run_undo(updater, installed) == ({}, None, [])


def test_after_update_commands_are_offered_and_run(tmp_path: Path) -> None:
    """
    Updating stretch4_body (from PyPI) and stretch4_tray (an editable clone) asks whether to run
    their after-update commands; those answered yes run once the update succeeded.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    tray = str(tmp_path / 'stretch4_tray')
    (tmp_path / 'stretch4_tray' / '.git').mkdir(parents=True)
    repo = {'name': 'stretch4_tray', 'path': tray, 'branch': 'main', 'sha': 'abc1234',
            'dirty': False, 'status': gitutil.GIT_BEHIND, 'detail': '', 'behind': 1}
    updater = PythonPackagesUpdater(repos_dir=str(tmp_path), install_clone=str(tmp_path / 'none'))
    installed = {BODY: (BODY, '2026.1.1', None), TRAY: (TRAY, '2026.1.1', tray)}
    with mock.patch.object(python_packages, 'installed_packages', return_value=installed), \
            mock.patch.object(python_packages, 'installed_git_revisions', return_value={}), \
            mock.patch.object(python_packages, 'github_repos', return_value=[]), \
            mock.patch.object(python_packages, 'pypi_info', return_value={'version': '2026.3.1', 'summary': ''}), \
            mock.patch.object(gitutil, 'statuses', return_value=[repo]), \
            mock.patch.object(gitutil, 'default_branches', return_value=['main']):
        result = updater.check()
    body = next(i for i in result.items if i.key == BODY)
    tray_item = next(i for i in result.items if i.key == 'repo:stretch4_tray')
    urdf = next(i for i in result.items if i.key == URDF)

    keys = [k for k, _ in updater.questions([body, tray_item, urdf])]
    assert keys == [f'after:{BODY}', f'after:{TRAY}']
    assert updater.questions([urdf]) == []
    question = dict(updater.questions([body]))[f'after:{BODY}']
    assert 'stretch_body_server --restart' in question

    updater.answers = {f'after:{BODY}': True, f'after:{TRAY}': True}
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run, \
            mock.patch.object(python_packages.shutil, 'which', side_effect=lambda c, **k: f'/bin/{c}'):
        assert updater.apply([body, tray_item], print)
    calls = [c.args[0] for c in run.call_args_list]
    assert calls[-2:] == [['/bin/stretch_body_server', '--restart'], ['/bin/stretch_tray', '--factory_reset']]

    # Answered no, or the update failed: nothing runs
    updater.answers = {f'after:{BODY}': False, f'after:{TRAY}': True}
    with mock.patch.object(python_packages, 'run_command', side_effect=lambda cmd, *a, **k: cmd[1] != 'pull') \
            as run, mock.patch.object(python_packages.shutil, 'which', side_effect=lambda c, **k: f'/bin/{c}'):
        assert not updater.apply([body, tray_item], print)
    assert not any(c.args[0][0].startswith('/bin/') for c in run.call_args_list)


def test_after_update_command_not_found(tmp_path: Path) -> None:
    """
    A command that can't be found is reported and fails the update.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    updater, result = run_check(tmp_path, {BODY: '2026.3.1'})
    body = next(i for i in result.items if i.key == BODY)
    updater.answers = {f'after:{BODY}': True}
    lines = []
    with mock.patch.object(python_packages, 'run_command', return_value=True), \
            mock.patch.object(python_packages.shutil, 'which', return_value=None):
        assert not updater.apply([body], lines.append)
    assert any('stretch_body_server --restart yourself' in line for line in lines)


def test_tag_apply_runs_after_update_commands(tmp_path: Path) -> None:
    """
    Installing a release asks about, and runs, the after-update commands of the packages it
    updates; tray isn't installed, so installing it asks nothing.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    updater, result = run_tag_check(tmp_path, {})
    items = [i for i in result.pending() if i.key in (BODY, TRAY)]
    assert [k for k, _ in updater.questions(items)] == [f'after:{BODY}']
    updater.answers = {f'after:{BODY}': True}
    with mock.patch.object(python_packages, 'run_command', return_value=True) as run, \
            mock.patch.object(python_packages.shutil, 'which', side_effect=lambda c, **k: f'/bin/{c}'):
        assert updater.apply(items, print)
    assert [c.args[0] for c in run.call_args_list][-1] == ['/bin/stretch_body_server', '--restart']
    assert not any(c.args[0][0] == '/bin/stretch_tray' for c in run.call_args_list)


def test_fresh_install_asks_no_after_update_questions(tmp_path: Path) -> None:
    """
    Installing stretch4_body and stretch4_tray for the first time (as stretch_install_new_robot.sh
    does with --auto_install --yes) offers no after-update commands: no server runs yet to restart.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    updater = PythonPackagesUpdater(repos_dir=str(tmp_path), install_clone=str(tmp_path / 'none'))
    with mock.patch.object(python_packages, 'installed_packages', return_value={}), \
            mock.patch.object(python_packages, 'installed_git_revisions', return_value={}), \
            mock.patch.object(python_packages, 'github_repos', return_value=[]), \
            mock.patch.object(python_packages, 'pypi_info', return_value={'version': '2026.3.1', 'summary': ''}), \
            mock.patch.object(gitutil, 'statuses', return_value=[]), \
            mock.patch.object(gitutil, 'default_branches', return_value=[]):
        result = updater.check()
    items = result.pending()
    assert {BODY, TRAY} <= {normalize(i.name) for i in items}
    assert updater.questions(items) == []
