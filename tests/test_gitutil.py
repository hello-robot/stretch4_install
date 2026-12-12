"""Tests of the read-only git status checks, against real repos with a local bare remote."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from stretch4_install.updaters import gitutil

pytestmark = pytest.mark.skipif(shutil.which('git') is None, reason='git is not installed')

GIT_IDENTITY = {'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.com',
                'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.com'}


def run_git(cwd: Path, *args: str) -> str:
    """
    Run a git command for test setup, failing the test if it fails.

    Args:
        cwd: Directory to run it in.
        *args: The git subcommand and its arguments.

    Returns:
        The command's stripped stdout.
    """
    env = dict(os.environ, **GIT_IDENTITY)
    return subprocess.run(['git', *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(repo: Path, name: str) -> None:
    """
    Add a file and commit it.

    Args:
        repo: The repo to commit in.
        name: File name to create, also used as the commit message.

    Returns:
        None.
    """
    (repo / name).write_text(name)
    run_git(repo, 'add', name)
    run_git(repo, 'commit', '-m', name)


@pytest.fixture
def repos(tmp_path: Path) -> dict[str, Path]:
    """
    Create a bare remote with one commit, and two clones of it.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        Paths of the 'remote', the clone under test ('local'), and a second clone
        ('other') used to push new commits.
    """
    remote, seed = tmp_path / 'remote.git', tmp_path / 'seed'
    run_git(tmp_path, 'init', '--bare', '-b', 'main', str(remote))
    run_git(tmp_path, 'clone', str(remote), str(seed))
    commit(seed, 'first')
    run_git(seed, 'push', 'origin', 'HEAD:main')
    local, other = tmp_path / 'checkouts' / 'local', tmp_path / 'other'
    run_git(tmp_path, 'clone', str(remote), str(local))
    run_git(tmp_path, 'clone', str(remote), str(other))
    return {'remote': remote, 'local': local, 'other': other}


def test_up_to_date(repos: dict[str, Path]) -> None:
    """
    A clone at the remote's commit is up to date and clean.

    Args:
        repos: The repos fixture.

    Returns:
        None.
    """
    status = gitutil.repo_status(str(repos['local']))
    assert status['status'] == gitutil.GIT_OK
    assert status['branch'] == 'main' and not status['dirty']


def test_remote_ahead_is_detected_without_fetching(repos: dict[str, Path]) -> None:
    """
    New remote commits are reported as an update, and the check does not fetch them.

    Once fetched, the clone is reported as behind by the number of commits.

    Args:
        repos: The repos fixture.

    Returns:
        None.
    """
    commit(repos['other'], 'second')
    run_git(repos['other'], 'push')
    before = run_git(repos['local'], 'rev-parse', 'origin/main')

    status = gitutil.repo_status(str(repos['local']))
    assert status['status'] == gitutil.GIT_UPDATE
    assert status['status'] in gitutil.GIT_NEEDS_PULL
    assert run_git(repos['local'], 'rev-parse', 'origin/main') == before   # Nothing fetched

    run_git(repos['local'], 'fetch')
    status = gitutil.repo_status(str(repos['local']))
    assert status['status'] == gitutil.GIT_BEHIND and status['behind'] == 1


def test_ahead_and_diverged(repos: dict[str, Path]) -> None:
    """
    Unpushed local commits are 'ahead'; local and remote commits together are 'diverged'.

    Args:
        repos: The repos fixture.

    Returns:
        None.
    """
    commit(repos['local'], 'local-change')
    assert gitutil.repo_status(str(repos['local']))['status'] == gitutil.GIT_AHEAD

    commit(repos['other'], 'remote-change')
    run_git(repos['other'], 'push')
    run_git(repos['local'], 'fetch')
    assert gitutil.repo_status(str(repos['local']))['status'] == gitutil.GIT_DIVERGED


def test_dirty_detached_and_no_upstream(repos: dict[str, Path]) -> None:
    """
    Uncommitted changes, a detached HEAD, and a branch with no upstream are each reported.

    Args:
        repos: The repos fixture.

    Returns:
        None.
    """
    local = repos['local']
    (local / 'first').write_text('edited')
    assert gitutil.repo_status(str(local))['dirty']
    run_git(local, 'checkout', '--', 'first')

    run_git(local, 'checkout', '--detach')
    assert gitutil.repo_status(str(local))['status'] == gitutil.GIT_DETACHED

    run_git(local, 'checkout', '-b', 'feature')
    assert gitutil.repo_status(str(local))['status'] == gitutil.GIT_NO_UPSTREAM


def test_deleted_branch_and_unreachable_remote(repos: dict[str, Path], tmp_path: Path) -> None:
    """
    An upstream branch deleted from the remote, and a remote that can't be reached, are reported.

    Args:
        repos: The repos fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    local = repos['local']
    run_git(repos['other'], 'push', 'origin', 'HEAD:gone')
    run_git(local, 'fetch')
    run_git(local, 'checkout', '-b', 'gone', '--track', 'origin/gone')
    run_git(repos['other'], 'push', 'origin', '--delete', 'gone')
    assert gitutil.repo_status(str(local))['status'] == gitutil.GIT_NO_BRANCH

    run_git(local, 'remote', 'set-url', 'origin', str(tmp_path / 'missing.git'))
    assert gitutil.repo_status(str(local))['status'] == gitutil.GIT_UNREACHABLE


def test_repos_in_lists_only_git_checkouts(repos: dict[str, Path], tmp_path: Path) -> None:
    """
    repos_in finds the checkouts in a folder and skips plain folders; a plain folder is not a repo.

    Args:
        repos: The repos fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    checkouts = tmp_path / 'checkouts'
    (checkouts / 'plain').mkdir()
    assert gitutil.repos_in(str(checkouts)) == [str(repos['local'])]
    assert gitutil.repos_in(str(tmp_path / 'nope')) == []
    assert gitutil.repo_status(str(checkouts / 'plain'))['status'] == gitutil.GIT_NOT_A_REPO


def test_default_branch(repos: dict[str, Path], tmp_path: Path) -> None:
    """
    The default branch comes from the remote as it is now, whatever branch the clone is on.

    Args:
        repos: The repos fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    run_git(repos['local'], 'checkout', '-b', 'feature')
    assert gitutil.default_branch(str(repos['local'])) == 'main'
    run_git(repos['other'], 'push', 'origin', 'HEAD:dev')
    run_git(repos['remote'], 'symbolic-ref', 'HEAD', 'refs/heads/dev')
    assert gitutil.default_branches([str(repos['local'])]) == ['dev']
    assert gitutil.default_branch(str(tmp_path)) == ''
