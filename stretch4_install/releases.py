"""
Release tags: a vYYYY.M.D_N git tag on every repo the stretch_update_* tools install from.

REx_create_git_release (in factory/) creates and removes the tags. stretch_update --tag
installs one, and stretch_update --list-tags lists them.
"""

from __future__ import annotations

import datetime
import json
import re
import subprocess
import urllib.request
from collections.abc import Iterable

from stretch4_install.updaters.gitutil import GIT_ENV, GIT_TIMEOUT_S

GITHUB_ORG = 'hello-robot'
# Tagged last when a release is created, so its tags list only complete releases
INSTALL_REPO = 'stretch4_install'
# Firmware is built from this repo's tags; it's private, so robots need a clone in ~/repos
FIRMWARE_REPO = 'stretch_firmware_ii'
TAG_RE = re.compile(r'^v(\d{4})\.(\d{1,2})\.(\d{1,2})_(\d+)$')
HTTP_TIMEOUT_S = 8.0


def parse_tag(tag: str) -> tuple[int, int, int, int] | None:
    """
    Split a release tag into its date and revision.

    Args:
        tag: A tag name, e.g. 'v2026.12.9_1'.

    Returns:
        (year, month, day, revision), or None if the name is not a release tag.
    """
    m = TAG_RE.match(tag)
    if not m:
        return None
    year, month, day, revision = (int(g) for g in m.groups())
    try:
        datetime.date(year, month, day)
    except ValueError:
        return None
    return year, month, day, revision


def is_release_tag(tag: str) -> bool:
    """
    Whether a tag name is a release tag.

    Args:
        tag: The tag name.

    Returns:
        True for names like v2026.12.9_1 with a valid date.
    """
    return parse_tag(tag) is not None


def tag_prefix(day: datetime.date) -> str:
    """
    The part of a release tag before the revision.

    Args:
        day: The release date.

    Returns:
        The prefix, e.g. 'v2026.12.9_' (no zero padding).
    """
    return f'v{day.year}.{day.month}.{day.day}_'


def next_tag(existing: Iterable[str], day: datetime.date) -> str:
    """
    Choose the tag for a new release on a given day.

    Args:
        existing: Tag names already in use, in any repo.
        day: The release date.

    Returns:
        The day's tag with a revision one above the highest one in use, starting at 1.
    """
    revisions = [parsed[3] for parsed in map(parse_tag, existing)
                 if parsed and parsed[:3] == (day.year, day.month, day.day)]
    return f'{tag_prefix(day)}{max(revisions, default=0) + 1}'


def sort_tags(tags: Iterable[str]) -> list[str]:
    """
    Sort release tags newest first, dropping names that aren't release tags.

    Args:
        tags: Tag names.

    Returns:
        The release tags, newest first.
    """
    return sorted((t for t in set(tags) if is_release_tag(t)), key=parse_tag, reverse=True)


def package_repo(package: str) -> str:
    """
    The GitHub repo a Stretch 4 pip package is built from.

    Args:
        package: The pip package name, e.g. 'hello-robot-stretch4-body'.

    Returns:
        The repo name, e.g. 'stretch4_body'.
    """
    name = re.sub(r'[-_.]+', '-', package).lower()
    if name.startswith('hello-robot-'):
        name = name[len('hello-robot-'):]
    return name.replace('-', '_')


def repo_url(repo: str) -> str:
    """
    HTTPS clone URL of a hello-robot repo.

    Args:
        repo: The repo name.

    Returns:
        The URL.
    """
    return f'https://github.com/{GITHUB_ORG}/{repo}'


def package_requirement(package: str, tag: str) -> str:
    """
    A pip requirement that builds a package from a release tag.

    Args:
        package: The pip package name.
        tag: The release tag.

    Returns:
        A PEP 508 direct reference, e.g. 'hello-robot-stretch4-body @ git+https://...@v2026.12.9_1'.
    """
    return f'{package} @ git+{repo_url(package_repo(package))}@{tag}'


def org_repo_name(url: str) -> str | None:
    """
    The repo name of a hello-robot GitHub URL.

    Args:
        url: A clone URL, e.g. from a .repos file.

    Returns:
        The repo name, or None if the URL is not a hello-robot GitHub repo.
    """
    m = re.match(rf'^(?:https://github\.com/|git@github\.com:){GITHUB_ORG}/([^/]+?)(?:\.git)?/?$', url)
    return m.group(1) if m else None


def remote_tag_sha(url: str, tag: str) -> tuple[bool, str]:
    """
    Look up a tag on a remote without fetching it.

    Args:
        url: The remote's URL, or a remote name when run inside a repo.
        tag: The tag name.

    Returns:
        A tuple of whether the remote could be queried, and the commit the tag points at
        ('' if the remote has no such tag).
    """
    try:
        res = subprocess.run(['git', 'ls-remote', '--tags', url, f'refs/tags/{tag}', f'refs/tags/{tag}^{{}}'],
                             capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_S,
                             env=GIT_ENV)
    except (OSError, subprocess.SubprocessError):
        return False, ''
    if res.returncode != 0:
        return False, ''
    refs = dict(reversed(line.split('\t', 1)) for line in res.stdout.splitlines() if '\t' in line)
    # An annotated tag lists its commit as the peeled ref (^{}); a lightweight one only once
    return True, refs.get(f'refs/tags/{tag}^{{}}') or refs.get(f'refs/tags/{tag}', '')


def list_release_tags() -> list[str]:
    """
    List the releases, from the tags of stretch4_install on GitHub.

    Uses GitHub's public API, so it needs neither gh nor credentials.

    Returns:
        The release tags, newest first.

    Raises:
        OSError: If GitHub could not be reached.
    """
    tags, page = [], 1
    while True:
        url = f'https://api.github.com/repos/{GITHUB_ORG}/{INSTALL_REPO}/tags?per_page=100&page={page}'
        req = urllib.request.Request(url, headers={'User-Agent': 'stretch_update'})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            batch = json.load(resp)
        tags += [t['name'] for t in batch]
        if len(batch) < 100:
            break
        page += 1
    return sort_tags(tags)
