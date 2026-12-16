"""
REx_create_git_release: tag every repo stretch_update installs from with a release tag.

It is not installed on the PATH. Run it from a computer where gh is logged in with push
access to the hello-robot repos:

    python3 -m stretch4_install.factory.REx_create_git_release             Tag each repo's default branch
    python3 -m stretch4_install.factory.REx_create_git_release --dry-run   Show what would be tagged
    python3 -m stretch4_install.factory.REx_create_git_release --remove v2026.12.9_1

The tag is vYYYY.M.D_N for today's date, with N counting that day's releases from 1.
Robots install a release with stretch_update --tag TAG, and list them with
stretch_update --list-tags.
"""

from __future__ import annotations

import argparse
import datetime
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from stretch4_install.paths import factory_os_dir
from stretch4_install.releases import (
    FIRMWARE_REPO,
    GITHUB_ORG,
    INSTALL_REPO,
    is_release_tag,
    next_tag,
    org_repo_name,
    package_repo,
    tag_prefix,
)
from stretch4_install.updaters.base import confirm
from stretch4_install.updaters.python_packages import CORE_PACKAGES
from stretch4_install.updaters.ros_workspace import REPOS_FILE, read_repos_file

PROG = 'python3 -m stretch4_install.factory.REx_create_git_release'


def release_repos() -> tuple[list[str], list[str]]:
    """
    List the repos a release tags: those the stretch_update_* tools install from.

    These are the repos of the core Python packages, the hello-robot repos in the ROS 2
    .repos file, and stretch_firmware_ii.

    Returns:
        A tuple of the repo names, in the order they are tagged (stretch4_install last,
        since its tags are the list of releases and should only gain a release once every
        other repo has it), and descriptions of the .repos entries that aren't tagged
        because they aren't hello-robot repos.
    """
    repos = [package_repo(p) for p in CORE_PACKAGES]
    skipped = []
    for name, spec in read_repos_file(str(factory_os_dir() / REPOS_FILE)).items():
        repo = org_repo_name(spec.get('url', ''))
        if repo:
            repos.append(repo)
        else:
            skipped.append(f'{name} ({spec.get("url", "no url")})')
    repos.append(FIRMWARE_REPO)
    ordered = [r for r in dict.fromkeys(repos) if r != INSTALL_REPO] + [INSTALL_REPO]
    return ordered, skipped


def gh(*args: str) -> tuple[bool, str, str]:
    """
    Run a gh command.

    Args:
        *args: The gh arguments.

    Returns:
        A tuple of whether it exited with status 0, its stripped stdout, and its stripped stderr.
    """
    try:
        res = subprocess.run(['gh', *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except OSError as e:
        return False, '', str(e)
    return res.returncode == 0, res.stdout.strip(), res.stderr.strip()


def require_gh() -> str | None:
    """
    Check that gh is installed and its active account can access GitHub.

    Returns:
        None if it can, else what to fix.
    """
    if shutil.which('gh') is None:
        return 'gh is not installed: see https://cli.github.com'
    # gh auth status --active would do, but the gh in Ubuntu 24.04 (2.45) doesn't have --active
    ok, _, err = gh('api', 'user')
    if not ok:
        return f'gh could not access GitHub: {err}\nIf it is not logged in, run: gh auth login'
    return None


def default_branch_head(repo: str) -> tuple[str, str]:
    """
    Find a repo's default branch and the commit at its head.

    Args:
        repo: The repo name.

    Returns:
        A tuple of the branch name and the full commit SHA.

    Raises:
        RuntimeError: If GitHub could not be read.
    """
    ok, branch, err = gh('api', f'repos/{GITHUB_ORG}/{repo}', '--jq', '.default_branch')
    if not ok or not branch:
        raise RuntimeError(f'{repo}: {err or "no default branch"}')
    ok, sha, err = gh('api', f'repos/{GITHUB_ORG}/{repo}/commits/{branch}', '--jq', '.sha')
    if not ok or not sha:
        raise RuntimeError(f'{repo} {branch}: {err or "no commit"}')
    return branch, sha


def tags_with_prefix(repo: str, prefix: str) -> list[str]:
    """
    List a repo's tags that start with a prefix.

    Args:
        repo: The repo name.
        prefix: The start of the tag names, e.g. 'v2026.12.9_'.

    Returns:
        The tag names.

    Raises:
        RuntimeError: If GitHub could not be read.
    """
    ok, out, err = gh('api', f'repos/{GITHUB_ORG}/{repo}/git/matching-refs/tags/{prefix}', '--jq', '.[].ref')
    if not ok:
        raise RuntimeError(f'{repo} tags: {err}')
    return [line.removeprefix('refs/tags/') for line in out.splitlines() if line]


def create_tag(repo: str, tag: str, sha: str) -> tuple[bool, str]:
    """
    Create a tag on GitHub, without a local clone.

    Args:
        repo: The repo name.
        tag: The tag name.
        sha: The commit to tag.

    Returns:
        A tuple of whether the tag was created, and gh's error message if not.
    """
    ok, _, err = gh('api', '-X', 'POST', f'repos/{GITHUB_ORG}/{repo}/git/refs',
                    '-f', f'ref=refs/tags/{tag}', '-f', f'sha={sha}')
    return ok, err


def delete_tag(repo: str, tag: str) -> tuple[bool, str]:
    """
    Delete a tag on GitHub.

    Args:
        repo: The repo name.
        tag: The tag name.

    Returns:
        A tuple of whether the tag was deleted, and gh's error message if not.
    """
    ok, _, err = gh('api', '-X', 'DELETE', f'repos/{GITHUB_ORG}/{repo}/git/refs/tags/{tag}')
    return ok, err


def create_release(dry_run: bool, assume_yes: bool, today: datetime.date | None = None) -> int:
    """
    Tag the head of every release repo's default branch with the next tag for today.

    If any repo can't be tagged, the tags already created are deleted again, so a
    release is all or nothing.

    Args:
        dry_run: Print the plan without tagging.
        assume_yes: Tag without asking.
        today: The release date, or None for today.

    Returns:
        Process exit status: 0 if the release was created (or a dry run), else 1.
    """
    repos, skipped = release_repos()
    today = today or datetime.date.today()
    print(f'Reading the default branch and tags of {len(repos)} repos...')
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            heads = list(pool.map(default_branch_head, repos))
            existing = [t for tags in pool.map(lambda r: tags_with_prefix(r, tag_prefix(today)), repos) for t in tags]
    except RuntimeError as e:
        print(f'Could not read {e}')
        return 1
    tag = next_tag(existing, today)

    print(f'\nRelease {tag}:')
    for repo, (branch, sha) in zip(repos, heads):
        print(f'  {repo:<28} {branch:<10} {sha[:7]}')
    for entry in skipped:
        print(f'  not tagged: {entry}, not a {GITHUB_ORG} repo')
    if dry_run:
        print('\nDry run: nothing was tagged.')
        return 0
    if not assume_yes and not confirm(f'\nTag these {len(repos)} commits as {tag} on GitHub?'):
        print('Nothing was tagged.')
        return 1

    created = []
    for repo, (_, sha) in zip(repos, heads):
        ok, err = create_tag(repo, tag, sha)
        if not ok:
            print(f'Could not tag {repo}: {err}')
            print('Removing the tags already created...')
            for done in reversed(created):
                removed, err = delete_tag(done, tag)
                print(f'  removed {tag} from {done}' if removed else f'  could not remove {tag} from {done}: {err}')
            return 1
        created.append(repo)
        print(f'  tagged {repo}')
    print(f'\nCreated release {tag}. Install it on a robot with: stretch_update --tag {tag}')
    return 0


def remove_release(tag: str, dry_run: bool, assume_yes: bool) -> int:
    """
    Delete a release tag from every release repo that has it.

    Args:
        tag: The release tag.
        dry_run: Print the plan without deleting.
        assume_yes: Delete without asking.

    Returns:
        Process exit status: 0 if every tag was deleted (or there were none, or a dry
        run), else 1.
    """
    if not is_release_tag(tag):
        print(f'{tag} is not a release tag: they look like v2026.12.9_1.')
        return 1
    repos, _ = release_repos()
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            present = list(pool.map(lambda r: tag in tags_with_prefix(r, tag), repos))
    except RuntimeError as e:
        print(f'Could not read {e}')
        return 1
    # stretch4_install first, so the release leaves stretch_update --list-tags before anything else changes
    tagged = sorted((r for r, has in zip(repos, present) if has), key=lambda r: r != INSTALL_REPO)
    if not tagged:
        print(f'No repo has the tag {tag}.')
        return 0

    print(f'{tag} is on:')
    for repo in tagged:
        print(f'  {repo}')
    if dry_run:
        print('\nDry run: nothing was removed.')
        return 0
    if not assume_yes and not confirm(f'\nDelete {tag} from these {len(tagged)} repos on GitHub?'):
        print('Nothing was removed.')
        return 1

    failed = []
    for repo in tagged:
        ok, err = delete_tag(repo, tag)
        if ok:
            print(f'  removed {tag} from {repo}')
        else:
            print(f'  could not remove {tag} from {repo}: {err}')
            failed.append(repo)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    """
    Entry point: create a release, or remove one with --remove.

    Args:
        argv: Arguments, or None to use sys.argv.

    Returns:
        Process exit status.
    """
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Tag the default branch of every repo stretch_update installs from with today's release tag "
                    '(vYYYY.M.D_N), using gh.',
        epilog='Robots install a release with: stretch_update --tag TAG')
    parser.add_argument('--remove', metavar='TAG', help='Delete release TAG from every repo instead')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be tagged or removed, change nothing')
    parser.add_argument('-y', '--yes', action='store_true', help='Do it without asking')
    args = parser.parse_args(argv)

    problem = require_gh()
    if problem:
        print(problem)
        return 1
    if args.remove:
        return remove_release(args.remove, args.dry_run, args.yes)
    return create_release(args.dry_run, args.yes)


if __name__ == '__main__':
    sys.exit(main())
