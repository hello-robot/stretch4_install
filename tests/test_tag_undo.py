"""Tests of recording where repos were before a release, and of going back, with real git repos."""

import subprocess
from pathlib import Path

import pytest

from stretch4_install.updaters import tag_undo
from stretch4_install.updaters.base import STATUS_ERROR, STATUS_INFO, STATUS_UPDATE, UpdateItem

FIRST, SECOND = 'v2026.12.9_1', 'v2026.12.16_1'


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


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """
    A repo on branch 'mine', ahead of releases FIRST and SECOND.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        The repo.
    """
    path = tmp_path / 'repo'
    path.mkdir()
    git(path, 'init', '-q', '-b', 'main')
    for n, tag in enumerate((FIRST, SECOND, None)):
        (path / 'file').write_text(str(n))
        git(path, 'add', '.')
        git(path, 'commit', '-qm', str(n))
        if tag:
            git(path, 'tag', '-a', tag, '-m', tag)
    git(path, 'checkout', '-q', '-b', 'mine')
    return path


def install(repo: Path, tag: str) -> None:
    """
    Record the repo and check out a release, as installing with --tag does.

    Args:
        repo: The repo.
        tag: The release.

    Returns:
        None.
    """
    tag_undo.record(str(repo), tag, 'fake', print)
    git(repo, 'checkout', '-q', tag)


def described(repo: Path) -> UpdateItem:
    """
    What --undo_tag reports for the repo.

    Args:
        repo: The repo.

    Returns:
        The item.
    """
    item = UpdateItem(key='repo', name='repo', status=STATUS_INFO)
    tag_undo.describe(item, str(repo), tag_undo.get(str(repo)), 'rebuild')
    return item


def test_undo_after_two_releases_goes_back_to_before_the_first(repo: Path) -> None:
    """
    Installing one release over another keeps where the repo was before either.

    Args:
        repo: The repo fixture.

    Returns:
        None.
    """
    install(repo, FIRST)
    install(repo, SECOND)
    assert (described(repo).status, described(repo).available) == (STATUS_UPDATE, 'mine')
    assert tag_undo.restore(str(repo), print)
    assert git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'mine'


def test_second_release_not_checked_out_can_still_be_undone(repo: Path) -> None:
    """
    When the second release was recorded but its checkout failed, the repo is still at the first,
    and can still be returned.

    Args:
        repo: The repo fixture.

    Returns:
        None.
    """
    install(repo, FIRST)
    tag_undo.record(str(repo), SECOND, 'fake', print)
    assert tag_undo.restore(str(repo), print)
    assert git(repo, 'rev-parse', '--abbrev-ref', 'HEAD') == 'mine'


def test_a_release_after_moving_on_is_recorded_anew(repo: Path) -> None:
    """
    After the user moves the repo off a release, the next release records where it is then.

    Args:
        repo: The repo fixture.

    Returns:
        None.
    """
    install(repo, FIRST)
    git(repo, 'checkout', '-q', 'main')
    install(repo, SECOND)
    assert described(repo).available == 'main'


def test_work_since_the_release_is_left_alone(repo: Path) -> None:
    """
    A repo with uncommitted changes is a problem, and one with commits made on top of the release
    is left as it is; neither is moved.

    Args:
        repo: The repo fixture.

    Returns:
        None.
    """
    install(repo, FIRST)
    (repo / 'file').write_text('changed')
    assert (described(repo).status, described(repo).action) == (STATUS_ERROR, '')
    assert not tag_undo.restore(str(repo), print)

    git(repo, 'commit', '-qam', 'my work')
    head = git(repo, 'rev-parse', 'HEAD')
    assert (described(repo).status, described(repo).action) == (STATUS_INFO, '')
    assert not tag_undo.restore(str(repo), print)
    assert git(repo, 'rev-parse', 'HEAD') == head


def test_deleted_branch_goes_back_to_its_commit(repo: Path) -> None:
    """
    When the branch was deleted since, the commit it was at is checked out.

    Args:
        repo: The repo fixture.

    Returns:
        None.
    """
    sha = git(repo, 'rev-parse', 'HEAD')
    install(repo, FIRST)
    git(repo, 'branch', '-D', 'mine')
    assert described(repo).available == sha[:7]
    assert tag_undo.restore(str(repo), print)
    assert git(repo, 'rev-parse', 'HEAD') == sha


def test_unwritable_or_corrupt_records(repo: Path, state_home: Path) -> None:
    """
    A records file that can't be read counts as empty, and one that can't be written is reported
    without stopping the install.

    Args:
        repo: The repo fixture.
        state_home: The folder used as $XDG_STATE_HOME.

    Returns:
        None.
    """
    folder = state_home / 'stretch4_install'
    folder.mkdir()
    (folder / 'before_tag.json').write_text('{broken')
    assert tag_undo.records('fake') == {}
    (folder / 'before_tag.json').unlink()
    folder.rmdir()
    folder.write_text('a file where the folder should be')
    lines: list[str] = []
    tag_undo.record(str(repo), FIRST, 'fake', lines.append)
    assert any('--undo_tag' in line for line in lines)
