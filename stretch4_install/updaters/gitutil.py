"""Read-only git status of local repos against their remotes."""

from __future__ import annotations

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

GIT_TIMEOUT_S = 15.0

# Repo states
GIT_OK = 'up to date'
GIT_BEHIND = 'behind'
GIT_UPDATE = 'update available'    # Remote has commits that aren't in the local object store
GIT_AHEAD = 'ahead'
GIT_DIVERGED = 'diverged'
GIT_DETACHED = 'detached HEAD'
GIT_NO_UPSTREAM = 'no upstream branch'
GIT_NO_BRANCH = 'branch not on remote'
GIT_UNREACHABLE = 'remote unreachable'
GIT_NOT_A_REPO = 'not a git repo'

# States where the remote has work the local checkout doesn't
GIT_NEEDS_PULL = (GIT_BEHIND, GIT_UPDATE)

# Never block on credential or host-key prompts
GIT_ENV = dict(os.environ,
               GIT_TERMINAL_PROMPT='0',
               GIT_ASKPASS='',
               SSH_ASKPASS='',
               GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new')


def git(repo: str, *cmd: str, timeout: float = GIT_TIMEOUT_S) -> tuple[bool, str]:
    """
    Run a git command in a repo without prompting.

    Args:
        repo: Path of the repo.
        *cmd: The git subcommand and its arguments.
        timeout: Seconds before the command is abandoned.

    Returns:
        A tuple of whether it exited with status 0, and its stripped stdout.
    """
    try:
        res = subprocess.run(['git', '-C', repo, *cmd], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, text=True, timeout=timeout, env=GIT_ENV)
        return res.returncode == 0, res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False, ''


def repo_status(repo: str) -> dict:
    """
    Report a repo's git state and whether its remote has newer commits.

    Read-only: the remote is queried with `git ls-remote` rather than fetched, so
    nothing in the repo changes.

    Args:
        repo: Path of the repo.

    Returns:
        A dict with name, path, branch, sha, dirty, status (a GIT_* value), detail,
        and behind (commit count, 0 when unknown).
    """
    out = {'name': os.path.basename(repo.rstrip('/')), 'path': repo, 'branch': '', 'sha': '',
           'dirty': False, 'status': GIT_NOT_A_REPO, 'detail': '', 'behind': 0}

    ok, _ = git(repo, 'rev-parse', '--git-dir')
    if not ok:
        return out

    ok, out['sha'] = git(repo, 'rev-parse', '--short', 'HEAD')
    if not ok:
        out['detail'] = 'no commits'
        return out

    _, porcelain = git(repo, 'status', '--porcelain', '--untracked-files=no')
    out['dirty'] = bool(porcelain)

    _, branch = git(repo, 'rev-parse', '--abbrev-ref', 'HEAD')
    out['branch'] = branch
    if branch == 'HEAD':
        out['status'] = GIT_DETACHED
        return out

    ok, upstream = git(repo, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}')
    if not ok or '/' not in upstream:
        out['status'] = GIT_NO_UPSTREAM
        return out

    remote, remote_branch = upstream.split('/', 1)
    ok, ls = git(repo, 'ls-remote', '--heads', remote, remote_branch)
    if not ok:
        out['status'] = GIT_UNREACHABLE
        out['detail'] = f'could not query {remote}'
        return out
    if not ls:
        out['status'] = GIT_NO_BRANCH
        out['detail'] = f'{upstream} no longer exists'
        return out

    remote_sha = ls.split()[0]
    _, local_sha = git(repo, 'rev-parse', 'HEAD')
    if remote_sha == local_sha:
        out['status'] = GIT_OK
        return out

    # The remote commit can only be compared once it is in the local object store
    # (someone fetched since it was pushed). If it isn't, the remote is simply ahead.
    have_remote, _ = git(repo, 'cat-file', '-e', f'{remote_sha}^{{commit}}')
    if not have_remote:
        out['status'] = GIT_UPDATE
        out['detail'] = f'{upstream} at {remote_sha[:7]}'
        return out

    behind, _ = git(repo, 'merge-base', '--is-ancestor', local_sha, remote_sha)
    ahead, _ = git(repo, 'merge-base', '--is-ancestor', remote_sha, local_sha)
    _, n_behind = git(repo, 'rev-list', '--count', f'{local_sha}..{remote_sha}')
    _, n_ahead = git(repo, 'rev-list', '--count', f'{remote_sha}..{local_sha}')
    if behind:
        out['status'] = GIT_BEHIND
        out['behind'] = int(n_behind) if n_behind.isdigit() else 0
        out['detail'] = f'{n_behind} commit(s) behind {upstream}'
    elif ahead:
        out['status'] = GIT_AHEAD
        out['detail'] = f'{n_ahead} unpushed commit(s) vs {upstream}'
    else:
        out['status'] = GIT_DIVERGED
        out['detail'] = f'{n_ahead} ahead / {n_behind} behind {upstream}'
    return out


def default_branch(repo: str, remote: str = 'origin') -> str:
    """
    The default branch of a repo's remote, as the remote reports it now.

    Args:
        repo: Path of the repo.
        remote: The remote to ask.

    Returns:
        The branch name, or '' if the remote couldn't be asked or has no default.
    """
    ok, out = git(repo, 'ls-remote', '--symref', remote, 'HEAD')
    if not ok:
        return ''
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == 'ref:' and parts[2] == 'HEAD' and parts[1].startswith('refs/heads/'):
            return parts[1][len('refs/heads/'):]
    return ''


def default_branches(repos: list[str]) -> list[str]:
    """
    Get the default branch of several repos' origin concurrently.

    Args:
        repos: Paths of the repos.

    Returns:
        One default_branch() per repo, in the same order.
    """
    if not repos:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(repos))) as pool:
        return list(pool.map(default_branch, repos))


def repos_in(directory: str) -> list[str]:
    """
    List the git repos directly inside a directory.

    Args:
        directory: The directory to search.

    Returns:
        Paths of the subdirectories that are git checkouts, sorted by name.
    """
    if not os.path.isdir(directory):
        return []
    return sorted((os.path.join(directory, d) for d in os.listdir(directory)
                   if os.path.exists(os.path.join(directory, d, '.git'))), key=str.lower)


def statuses(repos: list[str]) -> list[dict]:
    """
    Get the status of several repos concurrently.

    Args:
        repos: Paths of the repos.

    Returns:
        One repo_status() dict per repo, in the same order.
    """
    if not repos:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(repos))) as pool:
        return list(pool.map(repo_status, repos))
