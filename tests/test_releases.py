"""Tests of the release tag helpers, with git and GitHub replaced by fakes."""

import datetime
import io
import json
import subprocess
from unittest import mock

import pytest

from stretch4_install import releases

TAG = 'v2026.12.9_1'
DAY = datetime.date(2026, 12, 9)


@pytest.mark.parametrize('tag, parsed', [
    (TAG, (2026, 12, 9, 1)),
    ('v2026.1.31_12', (2026, 1, 31, 12)),
    ('v2026.02.03_1', (2026, 2, 3, 1)),
    ('v2026.2.30_1', None),     # No such date
    ('2026.12.9_1', None),
    ('v2026.12.9', None),
    ('v2026.12.9_x', None),
    ('main', None),
])
def test_parse_tag(tag: str, parsed: tuple[int, int, int, int] | None) -> None:
    """
    Release tags are vYYYY.M.D_N with a real date.

    Args:
        tag: The tag name.
        parsed: The expected (year, month, day, revision), or None.

    Returns:
        None.
    """
    assert releases.parse_tag(tag) == parsed
    assert releases.is_release_tag(tag) == (parsed is not None)


def test_next_tag() -> None:
    """
    A new release takes the day's highest revision plus one, ignoring other days.

    Returns:
        None.
    """
    assert releases.next_tag([], DAY) == TAG
    existing = ['v2026.12.9_1', 'v2026.12.9_3', 'v2026.12.8_7', 'v2026.12.19_9', 'main']
    assert releases.next_tag(existing, DAY) == 'v2026.12.9_4'
    assert releases.next_tag(existing, datetime.date(2026, 12, 1)) == 'v2026.12.1_1'
    assert releases.tag_prefix(DAY) == 'v2026.12.9_'


def test_sort_tags() -> None:
    """
    Release tags sort newest first by date then revision, numerically; other tags are dropped.

    Returns:
        None.
    """
    tags = ['v2026.12.9_2', 'v2026.12.10_1', 'v2026.12.9_10', 'main', 'v2025.1.1_1', 'v2026.12.9_2']
    assert releases.sort_tags(tags) == ['v2026.12.10_1', 'v2026.12.9_10', 'v2026.12.9_2', 'v2025.1.1_1']


def test_package_repo_and_requirement() -> None:
    """
    A pip package maps to its hello-robot repo, and to a requirement that builds it from a tag.

    Returns:
        None.
    """
    assert releases.package_repo('hello-robot-stretch4-body') == 'stretch4_body'
    assert releases.package_repo('hello_robot.stretch4-pyhesai_wrapper') == 'stretch4_pyhesai_wrapper'
    assert releases.package_requirement('hello-robot-stretch4-body', TAG) == \
        f'hello-robot-stretch4-body @ git+https://github.com/hello-robot/stretch4_body@{TAG}'


@pytest.mark.parametrize('url, name', [
    ('https://github.com/hello-robot/stretch4_ros2', 'stretch4_ros2'),
    ('https://github.com/hello-robot/HesaiLidar_ROS_2.0.git', 'HesaiLidar_ROS_2.0'),
    ('git@github.com:hello-robot/ros2_numpy.git', 'ros2_numpy'),
    ('https://github.com/Benjamin-Tan/vision_opencv', None),
    ('https://github.com/hello-robot-labs/x', None),
    ('https://example.com/hello-robot/x', None),
])
def test_org_repo_name(url: str, name: str | None) -> None:
    """
    Only hello-robot GitHub URLs name a repo that releases tag.

    Args:
        url: The clone URL.
        name: The expected repo name, or None.

    Returns:
        None.
    """
    assert releases.org_repo_name(url) == name


@pytest.mark.parametrize('stdout, returncode, expected', [
    (f'abc\trefs/tags/{TAG}\n', 0, (True, 'abc')),                                     # Lightweight tag
    (f'obj\trefs/tags/{TAG}\ncommit\trefs/tags/{TAG}^{{}}\n', 0, (True, 'commit')),   # Annotated tag
    ('', 0, (True, '')),
    ('', 128, (False, '')),
])
def test_remote_tag_sha(stdout: str, returncode: int, expected: tuple[bool, str]) -> None:
    """
    A tag's commit is read from git ls-remote, following annotated tags to their commit.

    Args:
        stdout: git ls-remote's output.
        returncode: Its exit status.
        expected: The expected result.

    Returns:
        None.
    """
    res = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr='')
    with mock.patch.object(releases.subprocess, 'run', return_value=res) as run:
        assert releases.remote_tag_sha('https://github.com/hello-robot/x', TAG) == expected
    assert run.call_args.args[0][:4] == ['git', 'ls-remote', '--tags', 'https://github.com/hello-robot/x']


def test_list_release_tags_pages_and_sorts() -> None:
    """
    Releases are read page by page from stretch4_install's tags, newest first.

    Returns:
        None.
    """
    first = [{'name': f'old-{i}'} for i in range(99)] + [{'name': 'v2026.12.8_1'}]
    second = [{'name': TAG}, {'name': 'v0.1.0'}]
    pages = [io.BytesIO(json.dumps(p).encode()) for p in (first, second)]
    with mock.patch.object(releases.urllib.request, 'urlopen', side_effect=pages) as urlopen:
        assert releases.list_release_tags() == [TAG, 'v2026.12.8_1']
    urls = [c.args[0].full_url for c in urlopen.call_args_list]
    assert urls[0].startswith('https://api.github.com/repos/hello-robot/stretch4_install/tags?')
    assert urls[1].endswith('page=2')
