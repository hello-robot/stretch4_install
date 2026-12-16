"""
Where each repo was before a tagged release was checked out in it, for --undo_tag.

Installing with --tag calls record() on a repo before it is moved to the tag, and
--undo_tag checks out what was recorded. The records are kept in
~/.local/state/stretch4_install/before_tag.json, by repo path. Installing one release over
another keeps the first record, so --undo_tag goes back to before any of them.
"""

from __future__ import annotations

import json
import os

from stretch4_install.paths import home_path
from stretch4_install.updaters import gitutil
from stretch4_install.updaters.base import (
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_UPDATE,
    Log,
    UpdateItem,
    run_command,
)


def state_path() -> str:
    """
    Path of the file holding the records.

    Returns:
        The path, in $XDG_STATE_HOME or ~/.local/state.
    """
    state = os.environ.get('XDG_STATE_HOME') or home_path('.local', 'state')
    return os.path.join(state, 'stretch4_install', 'before_tag.json')


def _load() -> dict[str, dict]:
    """
    Read every record.

    Returns:
        A mapping from each repo's real path to its record; empty if there are none.
    """
    try:
        with open(state_path(), encoding='utf-8') as f:
            records = json.load(f)
    except (OSError, ValueError):
        return {}
    return records if isinstance(records, dict) else {}


def records(updater: str) -> dict[str, dict]:
    """
    The records of the repos one updater moved to a release tag.

    Args:
        updater: The updater's name.

    Returns:
        A mapping from repo path to its record: branch ('' if HEAD was detached), sha, tag (the
        latest one checked out), commits (those of every tag checked out since), updater, and
        what record() was passed as extra.
    """
    return {path: r for path, r in _load().items() if r.get('updater') == updater}


def get(repo: str) -> dict | None:
    """
    The record of one repo.

    Args:
        repo: Path of the repo.

    Returns:
        The record, or None.
    """
    return _load().get(os.path.realpath(repo))


def put(repo: str, record: dict | None) -> None:
    """
    Replace or remove the record of one repo.

    Args:
        repo: Path of the repo.
        record: The new record, or None to remove it.

    Returns:
        None.

    Raises:
        OSError: If the records can't be written.
    """
    entries, path = _load(), os.path.realpath(repo)
    if entries.get(path) == record:
        return
    if record is None:
        del entries[path]
    else:
        entries[path] = record
    os.makedirs(os.path.dirname(state_path()), exist_ok=True)
    tmp = state_path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(entries, f, indent=1)
    os.replace(tmp, state_path())


def _head(repo: str) -> tuple[str, str]:
    """
    What a repo has checked out.

    Args:
        repo: Path of the repo.

    Returns:
        A tuple of the branch ('' if HEAD is detached) and the commit; both '' if it isn't a repo.
    """
    _, branch = gitutil.git(repo, 'rev-parse', '--abbrev-ref', 'HEAD')
    ok, sha = gitutil.git(repo, 'rev-parse', 'HEAD')
    return ('' if branch == 'HEAD' else branch, sha) if ok else ('', '')


def _at_tag(record: dict, branch: str, sha: str) -> bool:
    """
    Whether a repo is still where installing a release left it.

    Args:
        record: The repo's record.
        branch: The branch it is on, '' if detached.
        sha: The commit it is at.

    Returns:
        True if HEAD is detached at the commit of a tag checked out since the record was made.
    """
    return not branch and sha in record['commits']


def _is_back(record: dict, branch: str, sha: str) -> bool:
    """
    Whether a repo is where it was before the release.

    Args:
        record: The repo's record.
        branch: The branch it is on, '' if detached.
        sha: The commit it is at.

    Returns:
        True if it is on the recorded branch, or detached at the recorded commit.
    """
    return branch == record['branch'] and (bool(branch) or sha == record['sha'])


def record(repo: str, tag: str, updater: str, log: Log, **extra: str) -> None:
    """
    Record where a repo is, right before a release tag is checked out in it.

    Call it once the repo has the tag. A repo still at a release installed before keeps its
    record, so undoing goes back to before that release too.

    Args:
        repo: Path of the repo.
        tag: The tag about to be checked out.
        updater: Name of the updater moving the repo.
        log: Called with a message if the record can't be saved.
        **extra: What the updater needs to finish the undo, e.g. the package to reinstall.

    Returns:
        None.
    """
    branch, sha = _head(repo)
    ok, commit = gitutil.git(repo, 'rev-parse', '--verify', '--quiet', f'refs/tags/{tag}^{{commit}}')
    if not sha or not ok:
        return
    entry = get(repo)
    if entry is None or not _at_tag(entry, branch, sha):
        entry = {'branch': branch, 'sha': sha, 'commits': []}
    commits = entry['commits'] + ([commit] if commit not in entry['commits'] else [])
    try:
        put(repo, {**entry, 'tag': tag, 'commits': commits, 'updater': updater, **extra})
    except OSError as e:
        log(f"Couldn't record that {repo} was on {branch or sha}, so --undo_tag won't restore it: {e}")


def forget(repo: str) -> None:
    """
    Drop a repo's record, once it is undone or updated to the latest version.

    Args:
        repo: Path of the repo.

    Returns:
        None.
    """
    try:
        put(repo, None)
    except OSError:
        pass    # A record left behind is only offered again


def _target(repo: str, record: dict) -> str:
    """
    What to check out to bring a repo back.

    Args:
        repo: Path of the repo.
        record: Its record.

    Returns:
        The recorded branch, or the recorded commit if it was detached or the branch is gone.
    """
    branch = record['branch']
    if branch and gitutil.git(repo, 'rev-parse', '--verify', '--quiet', f'refs/heads/{branch}')[0]:
        return branch
    return record['sha']


def describe(item: UpdateItem, repo: str, record: dict, finish: str) -> None:
    """
    Make an item report whether a repo can be brought back, and to what.

    Only a repo still at the release is moved: one the user has since moved elsewhere, or
    committed to, is left alone.

    Args:
        item: The item; its status, available, detail and action are set.
        repo: Path of the repo.
        record: Its record.
        finish: What follows the checkout, e.g. 'pip install -e'.

    Returns:
        None.
    """
    branch, sha = _head(repo)
    item.status, item.action = STATUS_INFO, ''
    if not sha:
        item.detail = f'{repo} is no longer a git checkout'
        return
    target = _target(repo, record)
    shown = target if target == record['branch'] else target[:7]
    if _is_back(record, branch, sha):
        # Moved back by hand, or an earlier undo failed after the checkout
        item.status, item.action, item.available = STATUS_UPDATE, 'Restore', shown
        item.detail = f'already back on {shown}: {finish}'
    elif not _at_tag(record, branch, sha):
        item.detail = f'on {branch or sha[:7]}, so no longer at release {record["tag"]}: left as it is'
    elif gitutil.git(repo, 'status', '--porcelain', '--untracked-files=no')[1]:
        item.status, item.available = STATUS_ERROR, shown
        item.detail = f"uncommitted changes, so {shown} can't be checked out: commit or stash them"
    else:
        item.status, item.action, item.available = STATUS_UPDATE, 'Restore', shown
        item.detail = f'check out {shown} again, then {finish}'


def restore(repo: str, log: Log) -> bool:
    """
    Check out what a repo had before the release. Its record is kept: forget() it once the
    rest of the undo succeeds.

    Args:
        repo: Path of the repo.
        log: Called with each line of progress output.

    Returns:
        True if the repo is back. One changed since the check, or with uncommitted changes, is
        left alone.
    """
    entry = get(repo)
    branch, sha = _head(repo)
    if entry is None or not sha:
        log(f'{repo} has nothing to go back to.')
        return False
    if _is_back(entry, branch, sha):
        return True
    ok, changes = gitutil.git(repo, 'status', '--porcelain', '--untracked-files=no')
    if not ok or changes or not _at_tag(entry, branch, sha):
        log(f'{repo} has uncommitted changes or is no longer at {entry["tag"]}, so it was left as it is.')
        return False
    return all(run_command(['git', *cmd], log, cwd=repo, env=gitutil.GIT_ENV) for cmd in (
        ['-c', 'advice.detachedHead=false', 'checkout', _target(repo, entry)],
        ['submodule', 'update', '--init', '--recursive']))
