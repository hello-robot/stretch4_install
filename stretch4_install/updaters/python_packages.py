"""stretch_update_python_packages: Stretch 4 pip packages and the git repos in ~/repos."""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import distributions

from stretch4_install.paths import home_path
from stretch4_install.updaters import gitutil
from stretch4_install.updaters.base import (
    STATUS_INFO,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_OPTIONAL,
    STATUS_UPDATE,
    CheckResult,
    Log,
    UpdateItem,
    Updater,
    pip_env,
    run_command,
)

HTTP_TIMEOUT_S = 8.0
GITHUB_ORG = 'hello-robot'
REPO_PREFIX = 'stretch4'
PIP_PREFIX = 'hello-robot-stretch4'

# Installed on every robot, and installed by --auto_install when missing
CORE_PACKAGES = (
    'hello-robot-stretch4-body',
    'hello-robot-stretch4-urdf',
    'hello-robot-stretch4-kinematics',
    'hello-robot-stretch4-pyhesai-wrapper',
    'hello-robot-stretch4-tray',
    'hello-robot-stretch4-flying-gripper',
    'hello-robot-stretch4-install',
)

GROUP_PACKAGES = 'Installed packages'
GROUP_REPOS = 'Git repos in ~/repos'
GROUP_AVAILABLE_PIP = 'Available on PyPI'
GROUP_AVAILABLE_GIT = 'Available on GitHub'


def normalize(name: str) -> str:
    """
    Normalize a distribution name as PyPI does.

    Args:
        name: The distribution name.

    Returns:
        The lowercased name with runs of '-', '_' and '.' replaced by '-'.
    """
    return re.sub(r'[-_.]+', '-', name).lower()


def is_newer(candidate: str, installed: str) -> bool:
    """
    Compare two version strings.

    Args:
        candidate: The version that may be newer.
        installed: The installed version.

    Returns:
        True if candidate is strictly newer than installed.
    """
    try:
        from packaging.version import Version
        return Version(candidate) > Version(installed)
    except Exception:
        pass
    # Fallback: compare numeric components (versions here are date based, e.g. 2026.6.25)
    try:
        def to_tuple(v: str) -> tuple[int, ...]:
            return tuple(int(n) for n in re.findall(r'\d+', v))
        return to_tuple(candidate) > to_tuple(installed)
    except ValueError:
        return False


def _get_json(url: str) -> dict | list:
    """
    Fetch and decode a JSON document.

    Args:
        url: The URL to fetch.

    Returns:
        The decoded JSON.
    """
    req = urllib.request.Request(url, headers={'User-Agent': 'stretch_update'})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
        return json.load(resp)


def pypi_info(name: str) -> dict | None:
    """
    Look up a project's latest release on PyPI.

    Args:
        name: The project name.

    Returns:
        A dict with 'version' and 'summary', or None if PyPI has no such project or
        could not be reached.
    """
    try:
        info = _get_json(f'https://pypi.org/pypi/{name}/json').get('info') or {}
        return {'version': info.get('version'), 'summary': info.get('summary') or ''}
    except Exception:
        return None


def _editable_path(dist) -> str | None:
    """
    Source folder of an editable (pip install -e) install.

    Args:
        dist: An importlib.metadata Distribution.

    Returns:
        The source folder, or None if the install is not editable.
    """
    try:
        info = json.loads(dist.read_text('direct_url.json') or '{}')
        if info.get('dir_info', {}).get('editable') and info.get('url', '').startswith('file://'):
            return urllib.request.url2pathname(info['url'][len('file://'):])
    except Exception:
        pass
    return None


def installed_packages() -> dict[str, tuple[str, str, str | None]]:
    """
    Find the installed Stretch 4 packages.

    Returns:
        A mapping from normalized name to (display name, version, editable source
        folder or None). The first install found wins when a package is installed twice.
    """
    out = {}
    for dist in distributions():
        name = (dist.metadata.get('Name') or '').strip()
        key = normalize(name)
        if key.startswith(PIP_PREFIX) and key not in out:
            out[key] = (name, (dist.metadata.get('Version') or '').strip(), _editable_path(dist))
    return out


def github_repos() -> list[dict]:
    """
    List Hello Robot's public, non-archived Stretch 4 repos.

    Returns:
        Dicts with name, description and url, sorted by name.
    """
    repos, page = [], 1
    while True:
        batch = _get_json(f'https://api.github.com/orgs/{GITHUB_ORG}/repos?type=public&per_page=100&page={page}')
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    return sorted(({'name': r['name'], 'description': r.get('description') or '', 'url': r['clone_url']}
                   for r in repos if r['name'].lower().startswith(REPO_PREFIX) and not r.get('archived')),
                  key=lambda r: r['name'].lower())


class PythonPackagesUpdater(Updater):
    """Updates the hello-robot-stretch4-* pip packages and pulls the git repos in ~/repos."""

    name = 'python_packages'
    command = 'stretch_update_python_packages'
    title = 'Python Packages'
    description = ('Install and update the Stretch 4 Python packages (hello-robot-stretch4-*) from PyPI, '
                   'and pull the git repos in ~/repos.')

    def __init__(self, repos_dir: str | None = None) -> None:
        """
        Initialize the updater.

        Args:
            repos_dir: Folder of git repos to check, or None for ~/repos.

        Returns:
            None.
        """
        super().__init__()
        self.repos_dir = repos_dir or home_path('repos')
        self._clone_urls: dict[str, str] = {}
        self._repo_paths: dict[str, str] = {}

    def check(self) -> CheckResult:
        """
        Compare installed packages with PyPI, check ~/repos against their remotes, and
        list public Stretch 4 packages and repos that aren't installed.

        Returns:
            The check result.
        """
        result = CheckResult()
        installed = installed_packages()
        repo_paths = gitutil.repos_in(self.repos_dir)

        with ThreadPoolExecutor(max_workers=16) as pool:
            gh_future = pool.submit(github_repos)
            repo_future = pool.submit(gitutil.statuses, repo_paths)
            try:
                gh = gh_future.result()
            except Exception as e:
                gh = []
                result.warnings.append(f"Couldn't reach GitHub, so available repos are not listed ({e}).")
            candidates = set(installed) | {normalize(n) for n in CORE_PACKAGES} | \
                {normalize('hello-robot-' + r['name']) for r in gh}
            names = sorted(candidates)
            infos = dict(zip(names, pool.map(pypi_info, names)))
            repos = repo_future.result()

        pypi_reachable = any(infos.values())
        if not pypi_reachable:
            result.warnings.append("Couldn't reach PyPI, so package updates were not checked.")
            result.complete = False

        editable_dirs = {}
        core = {normalize(n) for n in CORE_PACKAGES}
        for key, (display, version, local) in sorted(installed.items()):
            info = infos.get(key)
            item = UpdateItem(key=display, name=display, status=STATUS_OK, installed=version, group=GROUP_PACKAGES)
            if local:
                # Editable installs are updated with git pull, never from PyPI
                where = local.replace(os.path.expanduser('~'), '~', 1)
                item.status = STATUS_INFO
                item.detail = f'editable install from {where}'
                editable_dirs[os.path.realpath(local)] = display
            elif info and info['version'] and is_newer(info['version'], version):
                item.status = STATUS_UPDATE
                item.available = info['version']
                item.action = 'Install'
            elif not info:
                item.status = STATUS_INFO
                item.detail = 'not checked' if not pypi_reachable else 'not on PyPI'
            result.items.append(item)

        for key in sorted(core - set(installed)):
            info = infos.get(key)
            display = next(n for n in CORE_PACKAGES if normalize(n) == key)
            result.items.append(UpdateItem(key=display, name=display, status=STATUS_MISSING,
                                           available=info['version'] if info else '', group=GROUP_PACKAGES,
                                           action='Install', detail='required, not installed'))

        self._repo_paths = {}
        for r in repos:
            self._repo_paths[r['name']] = r['path']
            pkg = editable_dirs.get(os.path.realpath(r['path']))
            where = r['branch'] or r['sha']
            item = UpdateItem(key=f'repo:{r["name"]}', name=r['name'], status=STATUS_INFO, installed=where,
                              group=GROUP_REPOS, detail=r['detail'] or r['status'])
            if r['status'] in gitutil.GIT_NEEDS_PULL:
                item.status = STATUS_UPDATE
                item.action = 'Git Pull'
            elif r['status'] == gitutil.GIT_OK:
                item.status = STATUS_OK
                item.detail = ''
            if pkg:
                item.detail = (item.detail + '; ' if item.detail else '') + f'installed as {pkg}'
            if r['dirty']:
                item.detail = (item.detail + '; ' if item.detail else '') + 'uncommitted changes'
            result.items.append(item)
        unreachable = [r['name'] for r in repos if r['status'] == gitutil.GIT_UNREACHABLE]
        if unreachable:
            result.warnings.append("Couldn't reach the remote of: " + ', '.join(unreachable)
                                   + '. They may need GitHub credentials.')

        for key in names:
            info = infos.get(key)
            if key in installed or key in core or not info:
                continue
            result.items.append(UpdateItem(key=key, name=key, status=STATUS_OPTIONAL, available=info['version'],
                                           detail=info['summary'], group=GROUP_AVAILABLE_PIP, action='Install'))

        local_names = {os.path.basename(p).lower() for p in os.listdir(self.repos_dir)} \
            if os.path.isdir(self.repos_dir) else set()
        self._clone_urls = {}
        for r in gh:
            if r['name'].lower() in local_names:
                continue
            self._clone_urls[f'clone:{r["name"]}'] = r['url']
            result.items.append(UpdateItem(key=f'clone:{r["name"]}', name=r['name'], status=STATUS_OPTIONAL,
                                           detail=r['description'], group=GROUP_AVAILABLE_GIT, action='Clone'))
        return result

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Install packages with one pip call, then pull and clone repos.

        Args:
            items: Items from the latest check() to install.
            log: Called with each line of progress output.

        Returns:
            True if every install succeeded.
        """
        ok = True
        packages = [i.name for i in items if i.group in (GROUP_PACKAGES, GROUP_AVAILABLE_PIP)]
        if packages:
            # One resolver run, so the packages' pins on each other are satisfied together
            ok &= run_command([sys.executable, '-m', 'pip', 'install', '--upgrade', *packages], log, env=pip_env())

        for item in items:
            if item.key.startswith('repo:'):
                path = self._repo_paths[item.name]
                ok &= run_command(['git', 'pull', '--ff-only'], log, cwd=path, env=gitutil.GIT_ENV)
            elif item.key.startswith('clone:'):
                os.makedirs(self.repos_dir, exist_ok=True)
                ok &= run_command(['git', 'clone', self._clone_urls[item.key],
                                   os.path.join(self.repos_dir, item.name)], log, env=gitutil.GIT_ENV)
        return ok


def main() -> int:
    """
    Entry point of stretch_update_python_packages.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.base import run_cli
    return run_cli(PythonPackagesUpdater())
