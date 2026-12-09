"""Tests of REx_create_git_release, with gh replaced by a fake GitHub."""

import datetime
from unittest import mock

import pytest

from stretch4_install.factory import REx_create_git_release as rel
from stretch4_install.releases import package_repo
from stretch4_install.updaters.python_packages import CORE_PACKAGES

DAY = datetime.date(2026, 12, 9)
REPOS = ['stretch4_body', 'stretch4_ros2', 'stretch4_install']


class FakeGitHub:
    """Repos with a default branch head and tags, that records the tags created and deleted."""

    def __init__(self, tags: dict[str, set[str]] | None = None, fail_create: str | None = None) -> None:
        """
        Initialize the fake.

        Args:
            tags: Existing tags per repo.
            fail_create: A repo where creating a tag fails.

        Returns:
            None.
        """
        self.tags = {r: set((tags or {}).get(r, ())) for r in REPOS}
        self.fail_create = fail_create
        self.log: list[tuple[str, str, str]] = []

    def default_branch_head(self, repo: str) -> tuple[str, str]:
        """
        A repo's default branch and head commit.

        Args:
            repo: The repo.

        Returns:
            ('main', a SHA derived from the repo name).
        """
        return 'main', f'{repo}-sha'

    def tags_with_prefix(self, repo: str, prefix: str) -> list[str]:
        """
        A repo's tags starting with a prefix.

        Args:
            repo: The repo.
            prefix: The prefix.

        Returns:
            The matching tags.
        """
        return [t for t in self.tags[repo] if t.startswith(prefix)]

    def create_tag(self, repo: str, tag: str, sha: str) -> tuple[bool, str]:
        """
        Create a tag, unless this repo is set to fail.

        Args:
            repo: The repo.
            tag: The tag.
            sha: The commit.

        Returns:
            (whether it was created, error message).
        """
        if repo == self.fail_create:
            return False, 'HTTP 403'
        self.tags[repo].add(tag)
        self.log.append(('create', repo, sha))
        return True, ''

    def delete_tag(self, repo: str, tag: str) -> tuple[bool, str]:
        """
        Delete a tag.

        Args:
            repo: The repo.
            tag: The tag.

        Returns:
            (True, '').
        """
        self.tags[repo].discard(tag)
        self.log.append(('delete', repo, tag))
        return True, ''

    def patch(self):
        """
        Patch this fake, and the repo list, into REx_create_git_release.

        Returns:
            The patcher, to use as a context manager.
        """
        return mock.patch.multiple(rel, default_branch_head=self.default_branch_head,
                                   tags_with_prefix=self.tags_with_prefix, create_tag=self.create_tag,
                                   delete_tag=self.delete_tag, release_repos=lambda: (list(REPOS), []))


def test_release_repos() -> None:
    """
    A release tags every core package's repo, the hello-robot repos of the .repos file and
    stretch_firmware_ii, once each, with stretch4_install last; third-party repos are skipped.

    Returns:
        None.
    """
    repos, skipped = rel.release_repos()
    assert repos[-1] == 'stretch4_install'
    assert len(repos) == len(set(repos))
    assert {package_repo(p) for p in CORE_PACKAGES} <= set(repos)
    assert {'stretch4_ros2', 'stretch4_web_teleop', 'stretch_firmware_ii'} <= set(repos)
    assert any('vision_opencv' in s for s in skipped)


def test_create_tags_every_repo_with_the_next_revision() -> None:
    """
    A release gets the day's next revision across all repos, and tags each repo's head in order.

    Returns:
        None.
    """
    github = FakeGitHub({'stretch4_body': {'v2026.12.9_1', 'v2026.12.9_2'}, 'stretch4_ros2': {'v2026.12.9_3'}})
    with github.patch():
        assert rel.create_release(dry_run=False, assume_yes=True, today=DAY) == 0
    assert github.log == [('create', r, f'{r}-sha') for r in REPOS]
    assert all('v2026.12.9_4' in github.tags[r] for r in REPOS)


@pytest.mark.parametrize('dry_run, answer', [(True, True), (False, False)])
def test_dry_run_or_declined_tags_nothing(dry_run: bool, answer: bool) -> None:
    """
    A dry run, or answering no, creates no tags.

    Args:
        dry_run: Whether to dry-run.
        answer: The answer to the confirmation prompt.

    Returns:
        None.
    """
    github = FakeGitHub()
    with github.patch(), mock.patch.object(rel, 'confirm', return_value=answer):
        assert rel.create_release(dry_run=dry_run, assume_yes=False, today=DAY) == (0 if dry_run else 1)
    assert github.log == []


def test_failed_tag_removes_the_tags_already_created() -> None:
    """
    If a repo can't be tagged, the tags created so far are deleted, so no partial release remains,
    and stretch4_install (tagged last) is never tagged.

    Returns:
        None.
    """
    github = FakeGitHub(fail_create='stretch4_ros2')
    with github.patch():
        assert rel.create_release(dry_run=False, assume_yes=True, today=DAY) == 1
    assert github.log == [('create', 'stretch4_body', 'stretch4_body-sha'),
                          ('delete', 'stretch4_body', 'v2026.12.9_1')]
    assert not any(github.tags.values())


def test_remove_deletes_from_stretch4_install_first() -> None:
    """
    Removing a release deletes it from stretch4_install first, then from the other repos that have it.

    Returns:
        None.
    """
    github = FakeGitHub({'stretch4_body': {'v2026.12.9_1', 'v2026.12.9_10'}, 'stretch4_install': {'v2026.12.9_1'}})
    with github.patch():
        assert rel.remove_release('v2026.12.9_1', dry_run=False, assume_yes=True) == 0
    assert github.log == [('delete', 'stretch4_install', 'v2026.12.9_1'), ('delete', 'stretch4_body', 'v2026.12.9_1')]
    assert github.tags['stretch4_body'] == {'v2026.12.9_10'}


@pytest.mark.parametrize('tag, code', [('v2026.12.9_5', 0), ('main', 1)])
def test_remove_missing_or_invalid_tag_deletes_nothing(tag: str, code: int) -> None:
    """
    Removing a tag no repo has succeeds without deleting anything; a non-release tag is refused.

    Args:
        tag: The tag to remove.
        code: The expected exit status.

    Returns:
        None.
    """
    github = FakeGitHub({'stretch4_body': {'v2026.12.9_1'}})
    with github.patch():
        assert rel.remove_release(tag, dry_run=False, assume_yes=True) == code
    assert github.log == []


def test_main_needs_gh() -> None:
    """
    Without a logged-in gh, nothing is read or tagged.

    Returns:
        None.
    """
    with mock.patch.object(rel, 'require_gh', return_value='gh is not logged in'), \
            mock.patch.object(rel, 'create_release') as create, mock.patch.object(rel, 'remove_release') as remove:
        assert rel.main([]) == 1
        assert rel.main(['--remove', 'v2026.12.9_1']) == 1
    create.assert_not_called()
    remove.assert_not_called()
