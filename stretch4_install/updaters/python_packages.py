"""
stretch_update_python_packages: Stretch 4 pip packages, the git repos in ~/repos, the
~/stretch4_install clone, and the clones that editable installs run from.

A clone behind its remote is pulled; when an editable install runs from it, the package
is then reinstalled from it, so compiled code and metadata follow the pull. A clone that
isn't on its remote's default branch is switched to it, unless it has uncommitted
changes: then it is reported as a problem and left as it is. A required package that
isn't installed, but whose clone is in ~/repos, is installed from that clone (pip install
-e) instead of from PyPI. Cloning a
repo asks whether to pip install it from the clone as well, as an editable install
(pip install -e); the answer defaults to yes.

Updating stretch4_body asks whether to restart the Stretch Body Server, and updating
stretch4_tray whether to reset the tray to its default configuration (AFTER_UPDATE).

With --tag, the core packages are installed from that release tag instead. A package with a
clone (the one its editable install runs from, else one in ~/repos or ~/stretch4_install) has
the tag checked out there and is installed from it (pip install -e); the others are built from
the tag on GitHub. A later run without --tag switches the clones back to their default branch,
and reinstalls the others from PyPI. --undo_tag returns the clones to where they were before
the release instead (see tag_undo.py), and reinstalls their packages from them.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import sysconfig
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import Distribution, distributions

from stretch4_install.paths import home_path
from stretch4_install.releases import (
    is_release_tag,
    org_repo_name,
    package_repo,
    package_requirement,
    remote_tag_sha,
    repo_url,
)
from stretch4_install.updaters import gitutil, tag_undo
from stretch4_install.updaters.base import (
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_OPTIONAL,
    STATUS_UPDATE,
    CheckResult,
    Log,
    Question,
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
    'hello-robot-stretch4-install',
    'hello-robot-stretch4-docking'
)

# Package -> (command offered once it is updated, what the command does)
AFTER_UPDATE = {
    'hello-robot-stretch4-body': (['stretch_body_server', '--restart'],
                                  'Restart the Stretch Body Server, so it runs the new stretch4_body'),
    'hello-robot-stretch4-tray': (['stretch_tray', '--factory_reset'],
                                  'Reset the Stretch tray to the new default configuration '
                                  '(the current one is backed up)'),
}

GROUP_PACKAGES = 'Installed packages'
GROUP_REPOS = 'Git repos'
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


def _git_install(dist: Distribution) -> tuple[str, str] | None:
    """
    The git revision a package was built from, for installs from a git URL.

    Args:
        dist: An importlib.metadata Distribution.

    Returns:
        A tuple of the requested revision (e.g. a tag) and the commit it resolved to,
        or None if the package was not installed from git.
    """
    try:
        vcs = json.loads(dist.read_text('direct_url.json') or '{}').get('vcs_info') or {}
    except Exception:
        return None
    if vcs.get('vcs') != 'git':
        return None
    return vcs.get('requested_revision') or '', vcs.get('commit_id') or ''


def installed_git_revisions() -> dict[str, tuple[str, str]]:
    """
    Find the installed Stretch 4 packages that were built from a git URL.

    Returns:
        A mapping from normalized name to (requested revision, commit). The first install
        found wins, as in installed_packages().
    """
    out, seen = {}, set()
    for dist in distributions():
        key = normalize((dist.metadata.get('Name') or '').strip())
        if not key.startswith(PIP_PREFIX) or key in seen:
            continue
        seen.add(key)
        rev = _git_install(dist)
        if rev is not None:
            out[key] = rev
    return out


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


def has_python_package(path: str) -> bool:
    """
    Whether a folder can be pip installed.

    Args:
        path: The folder.

    Returns:
        True if it has a pyproject.toml or setup.py.
    """
    return any(os.path.isfile(os.path.join(path, f)) for f in ('pyproject.toml', 'setup.py'))


def clone_package_name(path: str) -> str | None:
    """
    The pip package a clone holds, from its pyproject.toml or setup.py.

    Args:
        path: The clone's top folder.

    Returns:
        The package name as written there, or None if the clone has no package or its
        name can't be read.
    """
    try:
        with open(os.path.join(path, 'pyproject.toml'), encoding='utf-8') as f:
            text = f.read()
        try:
            import tomllib
            return (tomllib.loads(text).get('project') or {}).get('name') or None
        except ImportError:
            # Python 3.10: the first name = "..." of the [project] table
            m = re.search(r'^\[project\][^\[]*?^name\s*=\s*["\']([^"\']+)["\']', text, re.M | re.S)
            return m.group(1) if m else None
    except (OSError, ValueError):
        pass
    try:
        with open(os.path.join(path, 'setup.py'), encoding='utf-8') as f:
            m = re.search(r'\bname\s*=\s*["\']([^"\']+)["\']', f.read())
        return m.group(1) if m else None
    except OSError:
        return None


def built_from_other_commit(version: str, sha: str) -> bool:
    """
    Whether an editable install was built from another commit than its clone is at.

    stretch4_body puts the commit it was built from in its version (e.g.
    2026.12.6+5e889af), so its compiled code is known to be stale once the clone moves.

    Args:
        version: The installed version.
        sha: The full commit the clone is at.

    Returns:
        True if the version names a commit other than sha; False if it names none.
    """
    m = re.search(r'\+g?([0-9a-f]{7,40})\b', version)
    return m is not None and not sha.startswith(m.group(1))


def tilde(path: str) -> str:
    """
    Shorten a path in the home directory for display.

    Args:
        path: The path.

    Returns:
        The path with the home directory replaced by ~.
    """
    home = os.path.expanduser('~')
    return '~' + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def _ros_cache_path() -> str:
    """
    Path of the cache of which GitHub repos hold ROS 2 packages.

    Returns:
        The path, in $XDG_CACHE_HOME or ~/.cache.
    """
    cache = os.environ.get('XDG_CACHE_HOME') or home_path('.cache')
    return os.path.join(cache, 'stretch4_install', 'github_ros_repos.json')


def has_ros_packages(name: str, branch: str) -> bool | None:
    """
    Whether a GitHub repo holds ROS 2 packages: a package.xml anywhere in its tree.

    Args:
        name: Repo name in the GITHUB_ORG organization.
        branch: The branch to look at.

    Returns:
        True or False, or None if GitHub couldn't be asked (e.g. its rate limit was hit).
    """
    try:
        tree = _get_json(f'https://api.github.com/repos/{GITHUB_ORG}/{name}/git/trees/{branch}?recursive=1')
    except Exception:
        return None
    return any(re.search(r'(^|/)package\.xml$', e.get('path', '')) for e in tree.get('tree') or [])


def mark_ros_repos(repos: list[dict]) -> None:
    """
    Set each repo's 'ros_packages' to has_ros_packages(), or None when unknown.

    Answers are cached until the repo is pushed to again, since GitHub allows 60 API
    requests an hour without a token.

    Args:
        repos: Repos as github_repos() lists them; changed in place.

    Returns:
        None.
    """
    path = _ros_cache_path()
    try:
        with open(path) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    stale = [r for r in repos if (cache.get(r['name']) or {}).get('pushed_at') != r.get('pushed_at')]
    if stale:
        with ThreadPoolExecutor(max_workers=8) as pool:
            found = list(pool.map(lambda r: has_ros_packages(r['name'], r.get('branch') or 'HEAD'), stale))
        for r, ros in zip(stale, found):
            if ros is not None:
                cache[r['name']] = {'pushed_at': r.get('pushed_at'), 'ros_packages': ros}
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w') as f:
                json.dump(cache, f, indent=1)
        except OSError:
            pass
    for r in repos:
        entry = cache.get(r['name']) or {}
        r['ros_packages'] = entry.get('ros_packages') if entry.get('pushed_at') == r.get('pushed_at') else None


def github_repos() -> list[dict]:
    """
    List Hello Robot's public, non-archived Stretch 4 repos.

    Returns:
        Dicts with name, description, url, topics, branch (the default one), pushed_at
        and ros_packages (see mark_ros_repos()), sorted by name.
    """
    repos, page = [], 1
    while True:
        batch = _get_json(f'https://api.github.com/orgs/{GITHUB_ORG}/repos?type=public&per_page=100&page={page}')
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    out = sorted(({'name': r['name'], 'description': r.get('description') or '', 'url': r['clone_url'],
                   'topics': r.get('topics') or [], 'branch': r.get('default_branch') or '',
                   'pushed_at': r.get('pushed_at') or ''}
                  for r in repos if r['name'].lower().startswith(REPO_PREFIX) and not r.get('archived')),
                 key=lambda r: r['name'].lower())
    mark_ros_repos(out)
    return out


class PythonPackagesUpdater(Updater):
    """
    Updates the hello-robot-stretch4-* pip packages (hello-robot-stretch4-install included),
    and pulls the git repos in ~/repos, the ~/stretch4_install clone, and the clones that
    editable installs run from.
    """

    name = 'python_packages'
    command = 'stretch_update_python_packages'
    title = 'Python Packages'
    can_undo_tag = True
    description = ('Install and update the Stretch 4 Python packages (hello-robot-stretch4-*) from PyPI, '
                   'and pull the git repos in ~/repos, ~/stretch4_install and those of editable installs.')

    def __init__(self, repos_dir: str | None = None, install_clone: str | None = None) -> None:
        """
        Initialize the updater.

        Args:
            repos_dir: Folder of git repos to check, or None for ~/repos.
            install_clone: The stretch4_install clone the install guide has users make,
                or None for ~/stretch4_install. It is checked when it is a git checkout.

        Returns:
            None.
        """
        super().__init__()
        self.repos_dir = repos_dir or home_path('repos')
        self.install_clone = install_clone or home_path('stretch4_install')
        self._clone_urls: dict[str, str] = {}
        self._repo_paths: dict[str, str] = {}
        # Repo path -> source folder of the editable install that runs from it
        self._editable_sources: dict[str, str] = {}
        # Repo path -> (current branch, default branch) of clones to switch
        self._switches: dict[str, tuple[str, str]] = {}
        # Repo path -> name of the editable install that runs from it
        self._editable_packages: dict[str, str] = {}
        # Repo path -> whether to pull it first, for required packages not installed that
        # are installed from their clone (pip install -e) instead of from PyPI
        self._clone_installs: dict[str, bool] = {}
        # Normalized names of the packages the latest apply() updated
        self._updated: set[str] = set()
        # Packages built from a release tag that the latest check reports, to reinstall from PyPI
        self._from_release: set[str] = set()
        # Package -> (clone, source folder to pip install -e, whether to check out the tag),
        # for the packages the latest _check_tag() installs from their clone
        self._tag_clones: dict[str, tuple[str, str, bool]] = {}
        # Package -> clone, for the packages the latest _check_undo() can bring back
        self._undo_clones: dict[str, str] = {}

    def check(self) -> CheckResult:
        """
        Compare installed packages with PyPI, check ~/repos against their remotes, and
        list public Stretch 4 packages and repos that aren't installed.

        With a tag, checks the core packages against that release instead (see _check_tag()).
        With undo_tag, lists the clones to bring back from one (see _check_undo()).

        Returns:
            The check result.
        """
        if self.undo_tag:
            return self._check_undo()
        if self.tag:
            return self._check_tag()
        # stretch_update_ros_workspace offers the ROS 2 repos, to clone into the workspace
        from stretch4_install.updaters.ros_workspace import is_ros_repo, repos_file_names
        result = CheckResult()
        installed = installed_packages()
        revisions = installed_git_revisions()
        self._from_release = set()
        repo_paths = gitutil.repos_in(self.repos_dir)
        editable_repos = self._editable_repos(installed)
        extra = self._extra_repos(repo_paths, editable_repos)
        repo_paths = repo_paths + extra

        with ThreadPoolExecutor(max_workers=16) as pool:
            gh_future = pool.submit(github_repos)
            repo_future = pool.submit(gitutil.statuses, repo_paths)
            default_future = pool.submit(gitutil.default_branches, repo_paths)
            try:
                ros_names = repos_file_names()
                gh = [r for r in gh_future.result() if not is_ros_repo(r, ros_names)]
            except Exception as e:
                gh = []
                result.warnings.append(f"Couldn't reach GitHub, so available repos are not listed ({e}).")
            candidates = set(installed) | {normalize(n) for n in CORE_PACKAGES} | \
                {normalize('hello-robot-' + r['name']) for r in gh}
            names = sorted(candidates)
            infos = dict(zip(names, pool.map(pypi_info, names)))
            repos = repo_future.result()
            defaults = dict(zip(repo_paths, default_future.result()))

        pypi_reachable = any(infos.values())
        if not pypi_reachable:
            result.warnings.append("Couldn't reach PyPI, so package updates were not checked.")
            result.complete = False

        self._repo_paths, self._editable_sources, self._switches, self._editable_packages = {}, {}, {}, {}
        self._clone_installs = {}
        repo_by_real = {}
        for r in repos:
            r = dict(r, default_branch=defaults.get(r['path'], ''))
            if r['path'] in extra:
                # Named by its path, since ~/repos may hold another repo of the same name
                r['name'] = tilde(r['path'])
            self._repo_paths[r['name']] = r['path']
            repo_by_real[os.path.realpath(r['path'])] = r
        editable_top = {display: real for real, (display, _) in editable_repos.items()}
        # Repos listed as the editable install they hold, so not again under GROUP_REPOS
        claimed: set[str] = set()

        core = {normalize(n) for n in CORE_PACKAGES}
        for key, (display, version, local) in sorted(installed.items()):
            info = infos.get(key)
            item = UpdateItem(key=display, name=display, status=STATUS_OK, installed=version, group=GROUP_PACKAGES)
            if local:
                # Editable installs are updated with git pull, never from PyPI: the row
                # shows its clone's state and pulls it
                item.detail = f'editable install from {tilde(local)}'
                top = editable_top.get(display)
                r = repo_by_real.get(top) if top else None
                if r is not None and top not in claimed:
                    claimed.add(top)
                    self._editable_sources[r['path']] = local
                    self._editable_packages[r['path']] = display
                    item.key = f'repo:{r["name"]}'
                    item.installed = f'{version} ({r["branch"] or r["sha"]})' if version else r['branch'] or r['sha']
                    self._set_git_status(item, r)
                else:
                    item.status = STATUS_INFO
                    if r is None:
                        item.detail += ', not a git checkout, so not updated'
            elif is_release_tag(revisions.get(key, ('', ''))[0]):
                # Installed by stretch_update --tag; going back to the latest means PyPI's version
                item.status = STATUS_UPDATE
                item.available = info['version'] if info else ''
                item.action = 'Install'
                item.detail = f'built from release {revisions[key][0]}: reinstall from PyPI'
                self._from_release.add(display)
            elif info and info['version'] and is_newer(info['version'], version):
                item.status = STATUS_UPDATE
                item.available = info['version']
                item.action = 'Install'
            elif not info:
                item.status = STATUS_INFO
                item.detail = 'not checked' if not pypi_reachable else 'not on PyPI'
            result.items.append(item)

        missing = core - set(installed)
        # Clones of required packages that aren't installed: those are installed from the clone
        clones: dict[str, str] = {}
        for real, r in repo_by_real.items():
            name = clone_package_name(r['path']) if real not in claimed else None
            if name and normalize(name) in missing:
                clones.setdefault(normalize(name), real)
        for key in sorted(missing):
            info = infos.get(key)
            display = next(n for n in CORE_PACKAGES if normalize(n) == key)
            if key in clones:
                claimed.add(clones[key])
                result.items.append(self._clone_install_item(display, repo_by_real[clones[key]]))
                continue
            result.items.append(UpdateItem(key=display, name=display, status=STATUS_MISSING,
                                           available=info['version'] if info else '', group=GROUP_PACKAGES,
                                           action='Install', detail='required, not installed'))

        for real, r in repo_by_real.items():
            if real in claimed:
                continue
            item = UpdateItem(key=f'repo:{r["name"]}', name=r['name'], status=STATUS_INFO,
                              installed=r['branch'] or r['sha'], group=GROUP_REPOS)
            self._set_git_status(item, r)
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
        # Don't offer a second clone of a repo that is checked out elsewhere, e.g. ~/stretch4_install
        local_names |= {os.path.basename(p.rstrip('/')).lower() for p in extra}
        self._clone_urls = {}
        for r in gh:
            if r['name'].lower() in local_names:
                continue
            self._clone_urls[f'clone:{r["name"]}'] = r['url']
            result.items.append(UpdateItem(key=f'clone:{r["name"]}', name=r['name'], status=STATUS_OPTIONAL,
                                           detail=r['description'], group=GROUP_AVAILABLE_GIT, action='Clone'))
        return result

    def _set_git_status(self, item: UpdateItem, repo: dict) -> None:
        """
        Make an item report a clone's git state: a switch when it isn't on its remote's
        default branch (a problem when it has uncommitted changes), else an update to pull
        when the remote is ahead.

        Args:
            item: The item, whose detail is kept ahead of the git state.
            repo: The clone's gitutil.repo_status(), with its 'default_branch'.

        Returns:
            None.
        """
        state = repo['detail'] or repo['status']
        default = repo.get('default_branch') or ''
        current = repo['sha'] if repo['status'] == gitutil.GIT_DETACHED else repo['branch']
        if default and current and current != default:
            where = f'on {current}, not the default branch {default}'
            if repo['dirty']:
                item.status = STATUS_ERROR
                item.detail = '; '.join(p for p in (item.detail, where, 'it has uncommitted changes, so it '
                                                    "can't be switched: commit or stash them") if p)
            else:
                item.status, item.action, item.available = STATUS_UPDATE, 'Switch', default
                item.detail = '; '.join(p for p in (item.detail, f'{where}: switch to it and update') if p)
                self._switches[repo['path']] = (current, default)
            return
        if repo['status'] in gitutil.GIT_NEEDS_PULL:
            item.status, item.action = STATUS_UPDATE, 'Git Pull'
        elif repo['status'] == gitutil.GIT_OK:
            item.status, state = STATUS_OK, ''
        else:
            item.status = STATUS_INFO
        parts = [item.detail, state, 'uncommitted changes' if repo['dirty'] else '']
        item.detail = '; '.join(p for p in parts if p)

    def _clone_install_item(self, package: str, repo: dict) -> UpdateItem:
        """
        The item that installs a required package from its clone (pip install -e), in
        place of PyPI's version, after switching and pulling the clone when it needs it.

        A clone that can't be switched (uncommitted changes) or pulled (e.g. its remote is
        unreachable) is installed as it is.

        Args:
            package: The package's display name.
            repo: The clone's gitutil.repo_status(), with its 'default_branch'.

        Returns:
            The item, keyed repo:<name> like the clones of editable installs.
        """
        git = UpdateItem(key='', name='', status=STATUS_INFO)
        self._set_git_status(git, repo)
        pull = git.action in ('Switch', 'Git Pull')
        path = repo['path']
        self._editable_sources[path] = path
        self._editable_packages[path] = package
        self._clone_installs[path] = pull
        current = repo['branch'] or repo['sha']
        detail = f'required, not installed: pip install -e from {tilde(path)}'
        if git.status == STATUS_ERROR:
            detail += f' (on {current} with uncommitted changes, so installed from it as it is)'
        elif pull and git.detail:
            detail += f' ({git.detail})'
        return UpdateItem(key=f'repo:{repo["name"]}', name=package, status=STATUS_MISSING,
                          available=(git.available if git.action == 'Switch' else '') or current,
                          group=GROUP_PACKAGES, action='Install', detail=detail)

    @staticmethod
    def _editable_repos(installed: dict[str, tuple[str, str, str | None]]) -> dict[str, tuple[str, str]]:
        """
        Find the clones that editable installs run from.

        Args:
            installed: The installed packages, as installed_packages() returns them.

        Returns:
            A mapping from the real path of each clone's top folder (or of the source
            folder, when it isn't in a git checkout) to (package name, source folder).
        """
        out = {}
        for display, _, local in installed.values():
            if not local:
                continue
            ok, top = gitutil.git(local, 'rev-parse', '--show-toplevel')
            out[os.path.realpath(top if ok and top else local)] = (display, local)
        return out

    def _extra_repos(self, repo_paths: list[str], editable_repos: dict[str, tuple[str, str]]) -> list[str]:
        """
        The clones to check besides those in ~/repos: ~/stretch4_install, and the clones
        editable installs run from.

        Args:
            repo_paths: The repos found in ~/repos.
            editable_repos: The clones of editable installs, as _editable_repos() returns them.

        Returns:
            The paths of the git checkouts among them that aren't in repo_paths.
        """
        seen = {os.path.realpath(p) for p in repo_paths}
        out = []
        for path in [self.install_clone, *editable_repos]:
            real = os.path.realpath(path)
            if real in seen or not os.path.exists(os.path.join(path, '.git')):
                continue
            seen.add(real)
            out.append(path)
        return out

    def _packages_of(self, items: list[UpdateItem]) -> set[str]:
        """
        The packages that installing some items updates.

        Args:
            items: Items from the latest check().

        Returns:
            Normalized package names: those installed with pip, and the editable installs
            of the repos pulled. Packages not installed yet are left out: a fresh install
            (e.g. by stretch_install_new_robot.sh) has no server running to restart, nor
            configuration to reset.
        """
        out = set()
        for i in items:
            if not i.installed:
                continue
            if i.key.startswith('repo:'):
                pkg = self._editable_packages.get(self._repo_paths.get(i.key[len('repo:'):], ''))
                if pkg:
                    out.add(normalize(pkg))
            elif i.group in (GROUP_PACKAGES, GROUP_AVAILABLE_PIP):
                out.add(normalize(i.name))
        return out

    def questions(self, items: list[UpdateItem]) -> list[Question]:
        """
        Ask, for each repo to clone, whether to pip install it from the clone too, as an
        editable install (the default answer is yes), and for each package of AFTER_UPDATE
        being updated, whether to run its command afterwards.

        Args:
            items: The items about to be installed.

        Returns:
            (key, question, default) tuples; see Updater.questions().
        """
        out: list[Question] = [(f'pip:{i.key}', f'Also pip install {i.name} from its clone, as an editable install '
                                                '(pip install -e), in place of any version from PyPI?', True)
                               for i in items if i.key.startswith('clone:')]
        updating = self._packages_of(items)
        for pkg, (cmd, what) in AFTER_UPDATE.items():
            if pkg in updating:
                out.append((f'after:{pkg}', f'{what} once {pkg} is updated ({" ".join(cmd)})?'))
        return out

    def _run_after_update(self, log: Log) -> bool:
        """
        Run the AFTER_UPDATE command of each package updated whose question was answered yes.

        Args:
            log: Called with each line of progress output.

        Returns:
            True if every command ran and succeeded.
        """
        ok = True
        for pkg, (cmd, _) in AFTER_UPDATE.items():
            if pkg not in self._updated or not self.answers.get(f'after:{pkg}'):
                continue
            # pip puts the command next to this Python's scripts, which a GUI's PATH may lack
            dirs = [sysconfig.get_path('scripts'), sysconfig.get_path('scripts', f'{os.name}_user')]
            exe = shutil.which(cmd[0]) or shutil.which(cmd[0], path=os.pathsep.join(d for d in dirs if d))
            if not exe:
                log(f"Couldn't find {cmd[0]}: run {' '.join(cmd)} yourself.")
                ok = False
                continue
            ok &= run_command([exe, *cmd[1:]], log)
        return ok

    def _core_clones(self, installed: dict[str, tuple[str, str, str | None]]) -> dict[str, tuple[str, str]]:
        """
        Find the clone each core package is installed from when installing a release.

        That is the clone its editable install runs from, else a clone of its hello-robot
        repo in ~/repos, else ~/stretch4_install.

        Args:
            installed: The installed packages, as installed_packages() returns them.

        Returns:
            A mapping from normalized package name to (clone, source folder to install).
        """
        core = {normalize(n) for n in CORE_PACKAGES}
        out = {}
        for display, _, local in installed.values():
            if local and normalize(display) in core:
                ok, top = gitutil.git(local, 'rev-parse', '--show-toplevel')
                if ok and top:
                    out[normalize(display)] = (top, local)
        for path in [*gitutil.repos_in(self.repos_dir), self.install_clone]:
            if not os.path.exists(os.path.join(path, '.git')):
                continue
            key = normalize(clone_package_name(path) or '')
            if key not in core or key in out:
                continue
            # A fork, or the repo's predecessor, may hold the package but not the release
            _, origin = gitutil.git(path, 'remote', 'get-url', 'origin')
            if org_repo_name(origin) == package_repo(key):
                out[key] = (path, path)
        return out

    def _check_tag(self) -> CheckResult:
        """
        Check the core packages against release tag self.tag.

        A package with a clone (see _core_clones()) is current when it is an editable
        install of that clone, at the tag's commit. Any other is current when it was
        installed from the tag and the tag still points at the commit it was built from.
        The other clones in ~/repos are not checked.

        Returns:
            The check result.
        """
        result = CheckResult()
        installed = installed_packages()
        revisions = installed_git_revisions()
        clones = self._core_clones(installed)
        self._tag_clones = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            tag_shas = dict(zip(CORE_PACKAGES, pool.map(
                lambda p: remote_tag_sha(repo_url(package_repo(p)), self.tag), CORE_PACKAGES)))

        for package in CORE_PACKAGES:
            key = normalize(package)
            _, version, local = installed.get(key, (package, '', None))
            rev, commit = revisions.get(key, ('', ''))
            reachable, sha = tag_shas[package]
            item = UpdateItem(key=package, name=package, status=STATUS_UPDATE, available=self.tag,
                              installed=f'{version} ({rev})' if version and rev else version,
                              group=GROUP_PACKAGES, action='Install')
            if local and key not in clones:
                item.status, item.action = STATUS_INFO, ''
                item.detail = f'editable install from {tilde(local)}, not a git checkout, so not updated'
            elif not reachable:
                item.status, item.action = STATUS_ERROR, ''
                item.detail = f'could not reach {repo_url(package_repo(package))}'
                result.complete = False
            elif not sha:
                item.status, item.action = STATUS_ERROR, ''
                item.detail = f'{package_repo(package)} has no tag {self.tag}'
            elif key in clones:
                self._set_tag_clone(item, *clones[key], version, bool(local), sha)
            elif rev == self.tag and commit == sha:
                item.status, item.action = STATUS_OK, ''
            elif not version:
                item.status = STATUS_MISSING
                item.detail = 'required, not installed'
            result.items.append(item)
        return result

    def _set_tag_clone(self, item: UpdateItem, clone: str, source: str, version: str, editable: bool,
                       sha: str) -> None:
        """
        Make an item install its package from a clone at release tag self.tag.

        Args:
            item: The package's item, with the status of an update.
            clone: The clone's top folder.
            source: The folder in it to pip install.
            version: The installed version, or '' if not installed.
            editable: Whether the package is already an editable install of the clone.
            sha: The commit the tag points at.

        Returns:
            None.
        """
        _, head = gitutil.git(clone, 'rev-parse', 'HEAD')
        _, branch = gitutil.git(clone, 'rev-parse', '--abbrev-ref', 'HEAD')
        _, changes = gitutil.git(clone, 'status', '--porcelain', '--untracked-files=no')
        if version:
            item.installed = f'{version} ({head[:7] if branch == "HEAD" else branch})'
        else:
            item.status = STATUS_MISSING
        where = tilde(clone)
        if head != sha and changes:
            item.status, item.action = STATUS_ERROR, ''
            item.detail = (f"{where} has uncommitted changes, so {self.tag} can't be checked out there: "
                           'commit or stash them')
        elif head == sha and editable and not built_from_other_commit(version, sha):
            item.status, item.action = STATUS_OK, ''
        else:
            self._tag_clones[item.name] = (clone, source, head != sha)
            item.detail = (f'check out {self.tag} in {where}, then pip install -e' if head != sha else
                           f'{where} is at {self.tag}: pip install -e from it')

    def install_notes(self, items: list[UpdateItem]) -> list[str]:
        """
        Warn that installing a release moves clones to the tag and builds from source.

        Args:
            items: The items about to be installed.

        Returns:
            Lines to show before the confirmation prompt.
        """
        if self.undo_tag:
            return ['The packages are reinstalled from their clones; stretch4_body and stretch4_pyhesai_wrapper '
                    'are compiled, which takes a while.']
        if not self.tag:
            return []
        notes = [f'The packages are built from release {self.tag}; stretch4_body and '
                 'stretch4_pyhesai_wrapper are compiled, which takes a while.']
        if any(self._tag_clones.get(i.name, ('', '', False))[2] for i in items):
            notes.append(f'Clones are left at {self.tag} (a detached HEAD); their branches are kept. '
                         'Return to them with: stretch_update --undo_tag')
        return notes

    def _check_undo(self) -> CheckResult:
        """
        List the clones --tag moved to a release, and what they go back to.

        Returns:
            The check result. Packages built from a release on GitHub have no clone to bring
            back, so they are named in a warning.
        """
        result = CheckResult()
        installed = installed_packages()
        self._undo_clones = {}
        for clone, record in tag_undo.records(self.name).items():
            package = record['package']
            _, version, _ = installed.get(normalize(package), (package, '', None))
            item = UpdateItem(key=package, name=package, status=STATUS_INFO, group=GROUP_PACKAGES,
                              installed=f'{version} ({record["tag"]})' if version else '')
            tag_undo.describe(item, clone, record, f'pip install -e from {tilde(clone)}')
            self._undo_clones[package] = clone
            result.items.append(item)
        built = sorted(p for p, (rev, _) in installed_git_revisions().items() if is_release_tag(rev))
        if built:
            result.warnings.append(f'Built from a release on GitHub, with no clone to return: {", ".join(built)}. '
                                   f'Reinstall from PyPI with: {self.command} --auto_install')
        return result

    def _apply_undo(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Return clones to where they were before a release, then reinstall their packages.

        Args:
            items: Items from the latest _check_undo() to restore.
            log: Called with each line of progress output.

        Returns:
            True if every clone was returned and its package reinstalled. A clone whose package
            failed to reinstall keeps its record, so undoing again retries it.
        """
        self._updated = set()
        restored = [i.name for i in items if tag_undo.restore(self._undo_clones[i.name], log)]
        ok = len(restored) == len(items)
        if not restored:
            return ok
        sources = [arg for p in restored for arg in ('-e', tag_undo.get(self._undo_clones[p])['source'])]
        if not run_command([sys.executable, '-m', 'pip', 'install', *sources], log, env=pip_env()):
            return False
        for package in restored:
            tag_undo.forget(self._undo_clones[package])
        self._updated = {normalize(p) for p in restored}
        return self._run_after_update(log) and ok

    def _checkout_tag(self, package: str, log: Log) -> bool:
        """
        Check out release tag self.tag in a package's clone, fetching it first, and record
        where the clone was for --undo_tag.

        Args:
            package: The package, one of self._tag_clones.
            log: Called with each line of progress output.

        Returns:
            True if the clone is at the tag. One with uncommitted changes is left alone.
        """
        clone, source, _ = self._tag_clones[package]
        ok, changes = gitutil.git(clone, 'status', '--porcelain', '--untracked-files=no')
        if not ok or changes:
            # Changed since the check: the checkout would carry the changes over
            log(f'{tilde(clone)} has uncommitted changes, so {self.tag} was not checked out: commit or stash them.')
            return False
        if not run_command(['git', 'fetch', 'origin', 'tag', self.tag, '--no-tags'], log, cwd=clone,
                           env=gitutil.GIT_ENV):
            return False
        tag_undo.record(clone, self.tag, self.name, log, package=package, source=source)
        return all(run_command(['git', *cmd], log, cwd=clone, env=gitutil.GIT_ENV) for cmd in (
            ['-c', 'advice.detachedHead=false', 'checkout', self.tag],
            ['submodule', 'update', '--init', '--recursive']))

    def _apply_tag(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Install the given core packages from release tag self.tag: from their clone with the
        tag checked out (pip install -e), or else built from GitHub.

        Args:
            items: Items from the latest _check_tag() to install.
            log: Called with each line of progress output.

        Returns:
            True if every package installed. When a checkout or install fails, the clones are
            returned to where they were, so the next check doesn't take them for installed.
        """
        self._updated = set()
        packages = [i.name for i in items if i.group == GROUP_PACKAGES]
        if not packages:
            return True
        # Clone, the branch or commit it was on, and its --undo_tag record from an earlier release
        moved: list[tuple[str, str, dict | None]] = []
        ok = True
        for package in packages:
            clone, _, checkout = self._tag_clones.get(package, ('', '', False))
            if not checkout:
                continue
            _, branch = gitutil.git(clone, 'rev-parse', '--abbrev-ref', 'HEAD')
            _, head = gitutil.git(clone, 'rev-parse', 'HEAD')
            moved.append((clone, head if branch == 'HEAD' else branch, tag_undo.get(clone)))
            ok = self._checkout_tag(package, log)
            if not ok:
                break
        if not (ok and self._pip_install_tag(packages, log)):
            for clone, original, record in moved:
                _, branch = gitutil.git(clone, 'rev-parse', '--abbrev-ref', 'HEAD')
                if original in (branch, gitutil.git(clone, 'rev-parse', 'HEAD')[1]):
                    continue
                back = run_command(['git', '-c', 'advice.detachedHead=false', 'checkout', original], log, cwd=clone,
                                   env=gitutil.GIT_ENV)
                run_command(['git', 'submodule', 'update', '--init', '--recursive'], log, cwd=clone,
                            env=gitutil.GIT_ENV)
                if back and record is None:
                    tag_undo.forget(clone)    # Nothing left to undo
            return False
        self._updated = {normalize(p) for p in packages}
        return self._run_after_update(log)

    def _pip_install_tag(self, packages: list[str], log: Log) -> bool:
        """
        Pip install core packages of release tag self.tag, once their clones are at it.

        Args:
            packages: The packages to install.
            log: Called with each line of progress output.

        Returns:
            True if every package installed.
        """
        from_github = [p for p in packages if p not in self._tag_clones]
        # pip keeps an installed package whose version string matches the tag's build, so
        # force the reinstall; --no-deps stops it reinstalling every dependency as well
        if from_github and not run_command(
                [sys.executable, '-m', 'pip', 'install', '--force-reinstall', '--no-deps',
                 *(package_requirement(p, self.tag) for p in from_github)], log, env=pip_env()):
            return False
        # One resolver run for the clones, so pins on each other are met by the release rather
        # than from PyPI. It also adds any dependency the packages built from GitHub need;
        # those packages themselves are now satisfied
        editable = [arg for p in packages if p in self._tag_clones for arg in ('-e', self._tag_clones[p][1])]
        return run_command([sys.executable, '-m', 'pip', 'install', *from_github, *editable], log, env=pip_env())

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Install packages with one pip call, then pull and clone repos.

        Packages built from a release tag are first reinstalled from PyPI, since pip would
        keep them when PyPI has the same version string. With a tag, installs from that
        release instead (see _apply_tag()); with undo_tag, undoes that (see _apply_undo()).

        Args:
            items: Items from the latest check() to install.
            log: Called with each line of progress output.

        Returns:
            True if every install succeeded.
        """
        if self.undo_tag:
            return self._apply_undo(items, log)
        if self.tag:
            return self._apply_tag(items, log)
        ok = True
        self._updated = set()
        # Editable installs (key repo:...) are pulled below, never installed from PyPI
        packages = [i.name for i in items
                    if i.group in (GROUP_PACKAGES, GROUP_AVAILABLE_PIP) and not i.key.startswith('repo:')]
        from_release = [p for p in packages if p in self._from_release]
        if from_release:
            ok &= run_command([sys.executable, '-m', 'pip', 'install', '--force-reinstall', '--no-deps', *from_release],
                              log, env=pip_env())
        if packages:
            # One resolver run, so the packages' pins on each other are satisfied together
            installed = run_command([sys.executable, '-m', 'pip', 'install', '--upgrade', *packages], log,
                                    env=pip_env())
            ok &= installed
            if installed and ok:
                self._updated |= {normalize(p) for p in packages}

        for item in items:
            if item.key.startswith('repo:'):
                path = self._repo_paths[item.key[len('repo:'):]]
                pulled = True
                if path in self._switches:
                    current, default = self._switches[path]
                    _, changes = gitutil.git(path, 'status', '--porcelain', '--untracked-files=no')
                    if changes:
                        # Changed since the check: switching would carry the changes over
                        log(f'{tilde(path)} has uncommitted changes, so it was left on {current}: '
                            f'commit or stash them, then update again to switch it to {default}.')
                        ok = False
                        continue
                    # git checkout makes a local branch that tracks origin's when there is none
                    pulled = run_command(['git', 'fetch', 'origin'], log, cwd=path, env=gitutil.GIT_ENV) and \
                        run_command(['git', 'checkout', default], log, cwd=path, env=gitutil.GIT_ENV)
                # A clone installed as it is (see _clone_install_item()) isn't pulled
                if self._clone_installs.get(path, True):
                    pulled = pulled and run_command(['git', 'pull', '--ff-only'], log, cwd=path, env=gitutil.GIT_ENV)
                ok &= pulled
                source = self._editable_sources.get(path)
                if pulled and source:
                    # Rebuild or install, so compiled code and the installed version match the clone
                    rebuilt = run_command([sys.executable, '-m', 'pip', 'install', '-e', source], log, env=pip_env())
                    ok &= rebuilt
                    if rebuilt:
                        self._updated.add(normalize(self._editable_packages[path]))
                        tag_undo.forget(path)    # On the latest version now, so there is no release to undo
            elif item.key.startswith('clone:'):
                os.makedirs(self.repos_dir, exist_ok=True)
                dest = os.path.join(self.repos_dir, item.name)
                cloned = run_command(['git', 'clone', self._clone_urls[item.key], dest], log, env=gitutil.GIT_ENV)
                ok &= cloned
                if cloned and self.answers.get(f'pip:{item.key}'):
                    if has_python_package(dest):
                        ok &= run_command([sys.executable, '-m', 'pip', 'install', '-e', dest], log, env=pip_env())
                    else:
                        log(f'{item.name} has no pyproject.toml or setup.py, so it was not pip installed.')
        return self._run_after_update(log) and ok


def main() -> int:
    """
    Entry point of stretch_update_python_packages.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.base import run_cli
    return run_cli(PythonPackagesUpdater())
