"""
stretch_update_ros_workspace: the ROS 2 workspace (~/ament_ws) and its repos.

Hello Robot's other public ROS 2 repos on GitHub are offered too, to clone into the
workspace's src folder (stretch_update_python_packages leaves them out of ~/repos).

With --tag, each hello-robot repo in the .repos file is checked out at that release tag
instead. A later run without --tag puts repos sitting at a release tag back on their
.repos branch; --undo_tag puts them back where they were before the release (see tag_undo.py).
"""

from __future__ import annotations

import os
import re
import shlex
from concurrent.futures import ThreadPoolExecutor

from stretch4_install.paths import factory_os_dir
from stretch4_install.releases import GITHUB_ORG, org_repo_name, remote_tag_sha, sort_tags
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
    UpdateItem,
    Updater,
    run_command,
)

ROS_DISTRO = 'jazzy'
REPOS_FILE = f'stretch_ros2_{ROS_DISTRO}.repos'
GROUP_WORKSPACE = 'Workspace'
GROUP_REPOS = 'Repos in the workspace'
GROUP_AVAILABLE_GIT = 'Available on GitHub'
WORKSPACE_KEY = 'workspace'


def workspace_dir() -> str:
    """
    Path of the ROS 2 workspace.

    Honors STRETCH_AMENT_WS, then the sourced workspace (COLCON_PREFIX_PATH), and
    falls back to ~/ament_ws.

    Returns:
        The workspace path.
    """
    ws = os.environ.get('STRETCH_AMENT_WS', '')
    if not ws:
        prefix = os.environ.get('COLCON_PREFIX_PATH', '').split(':')[0]
        ws = os.path.dirname(prefix) if prefix else ''
    return os.path.expanduser(ws or '~/ament_ws')


def read_repos_file(path: str) -> dict[str, dict[str, str]]:
    """
    Read a vcstool .repos file.

    Only the flat layout used by Hello Robot's .repos files is supported, which avoids
    a YAML dependency.

    Args:
        path: Path of the .repos file.

    Returns:
        A mapping from repo folder name to its 'type', 'url' and 'version'.
    """
    repos: dict[str, dict[str, str]] = {}
    current = None
    with open(path) as f:
        for line in f:
            if not line.strip() or line.lstrip().startswith('#') or line.startswith('repositories:'):
                continue
            m = re.match(r'^  (\S[^:]*):\s*$', line)
            if m:
                current = repos.setdefault(m.group(1), {})
                continue
            m = re.match(r'^    (\w+):\s*(.+?)\s*$', line)
            if m and current is not None:
                current[m.group(1)] = m.group(2)
    return repos


def repos_file_names() -> set[str]:
    """
    The repos the workspace's .repos file lists.

    Returns:
        Their folder names, lowercased; empty if the file can't be read.
    """
    try:
        return {name.lower() for name in read_repos_file(str(factory_os_dir() / REPOS_FILE))}
    except OSError:
        return set()


def is_ros_repo(repo: dict, ros_names: set[str]) -> bool:
    """
    Whether a GitHub repo holds ROS 2 packages, so belongs in the workspace rather than ~/repos.

    Args:
        repo: A repo as github_repos() lists it.
        ros_names: The lowercased repo names of the .repos file.

    Returns:
        True if the .repos file lists it or it has a package.xml (its 'ros_packages').
        When that is unknown, True if its name has a 'ros' or 'ros2' part (e.g.
        stretch4_ros2) or it has a ros or ros2 topic on GitHub.
    """
    name = repo['name'].lower()
    if name in ros_names:
        return True
    if repo.get('ros_packages') is not None:
        return bool(repo['ros_packages'])
    return (re.search(r'(^|[_-])ros2?([_-]|$)', name) is not None
            or bool({'ros', 'ros2'} & {t.lower() for t in repo.get('topics') or []}))


def release_tag_at_head(repo: str) -> str | None:
    """
    The release tag a repo's checkout is at, if any.

    Args:
        repo: Path of the repo.

    Returns:
        The newest release tag pointing at HEAD, or None.
    """
    _, out = gitutil.git(repo, 'tag', '--points-at', 'HEAD')
    tags = sort_tags(out.split())
    return tags[0] if tags else None


class RosWorkspaceUpdater(Updater):
    """Creates the ROS 2 workspace, or pulls its repos and rebuilds it."""

    name = 'ros_workspace'
    command = 'stretch_update_ros_workspace'
    title = 'ROS 2 Workspace'
    can_undo_tag = True
    description = ('Create the Stretch ROS 2 workspace (~/ament_ws), or pull its repos, '
                   'install their dependencies and rebuild it. Hello Robot\'s other ROS 2 repos '
                   'can be cloned into it.')

    def __init__(self, ws: str | None = None) -> None:
        """
        Initialize the updater.

        Args:
            ws: Workspace path, or None to find it with workspace_dir().

        Returns:
            None.
        """
        super().__init__()
        self.ws = ws or workspace_dir()
        self.repos_file = str(factory_os_dir() / REPOS_FILE)
        # The .repos file as the latest check read it
        self._expected: dict[str, dict[str, str]] = {}
        # Item key -> clone URL of the ROS 2 repos available on GitHub
        self._clone_urls: dict[str, str] = {}

    @property
    def src(self) -> str:
        """
        The workspace's src directory.

        Returns:
            The path of <workspace>/src.
        """
        return os.path.join(self.ws, 'src')

    def check(self) -> CheckResult:
        """
        Check that the workspace exists, that it has every repo in the .repos file, and
        whether its repos are behind their remotes.

        A repo left at a release tag by --tag is reported as an update that checks out
        its .repos branch again. With a tag, checks the repos against that release
        instead (see _check_tag()). With undo_tag, lists the repos to bring back from one.

        Returns:
            The check result.
        """
        result = CheckResult()
        if self.undo_tag:
            for path, record in self._undo_records().items():
                item = UpdateItem(key=os.path.basename(path), name=os.path.basename(path), status=STATUS_INFO,
                                  group=GROUP_REPOS, installed=record['tag'], needs_terminal=True)
                tag_undo.describe(item, path, record, 'rebuild the workspace')
                result.items.append(item)
            return result
        if not os.path.isdir(self.src):
            result.items.append(UpdateItem(
                key=WORKSPACE_KEY, name=self.ws, status=STATUS_MISSING, group=GROUP_WORKSPACE, action='Create',
                detail='workspace not found: it will be created and built', needs_terminal=True))
            return result

        built = os.path.isfile(os.path.join(self.ws, 'install', 'setup.bash'))
        result.items.append(UpdateItem(
            key=WORKSPACE_KEY, name=self.ws, status=STATUS_OK if built else STATUS_INFO, group=GROUP_WORKSPACE,
            installed='built' if built else 'not built',
            detail='' if built else 'it is rebuilt when a repo is updated'))

        try:
            expected = read_repos_file(self.repos_file)
        except OSError as e:
            expected = {}
            result.warnings.append(f'Could not read {self.repos_file}: {e}')
        self._expected = expected
        if self.tag:
            return self._check_tag(result)

        statuses = gitutil.statuses(gitutil.repos_in(self.src))
        present = {s['name'] for s in statuses}
        for s in statuses:
            item = UpdateItem(key=s['name'], name=s['name'], status=STATUS_INFO, group=GROUP_REPOS,
                              installed=f'{s["branch"] or "@"} {s["sha"]}'.strip(),
                              detail=s['detail'] or s['status'], needs_terminal=True)
            release = release_tag_at_head(s['path']) if s['status'] == gitutil.GIT_DETACHED else None
            if s['status'] in gitutil.GIT_NEEDS_PULL:
                item.status = STATUS_UPDATE
                item.action = 'Git Pull'
            elif s['status'] == gitutil.GIT_OK:
                item.status = STATUS_OK
                item.detail = ''
            elif release and expected.get(s['name'], {}).get('version'):
                branch = expected[s['name']]['version']
                item.status = STATUS_UPDATE
                item.action = 'Checkout'
                item.available = branch
                item.detail = f'at release {release}: check out {branch} again'
            if s['dirty']:
                item.detail = (item.detail + '; ' if item.detail else '') + 'uncommitted changes'
            result.items.append(item)

        for name, spec in expected.items():
            if name not in present:
                result.items.append(UpdateItem(
                    key=name, name=name, status=STATUS_MISSING, group=GROUP_REPOS, available=spec.get('version', ''),
                    detail=f'in {REPOS_FILE} but not in the workspace', action='Clone', needs_terminal=True))

        self._add_available(result, present | set(expected))

        unreachable = [s['name'] for s in statuses if s['status'] == gitutil.GIT_UNREACHABLE]
        if unreachable:
            result.warnings.append("Couldn't reach the remote of: " + ', '.join(unreachable))
            result.complete = False
        return result

    def _undo_records(self) -> dict[str, dict]:
        """
        Where this workspace's repos were before --tag moved them to a release.

        Returns:
            A mapping from repo path to its record, as tag_undo.records() returns them.
        """
        src = os.path.realpath(self.src)
        return {path: r for path, r in tag_undo.records(self.name).items() if os.path.dirname(path) == src}

    def _add_available(self, result: CheckResult, known: set[str]) -> None:
        """
        List Hello Robot's ROS 2 repos on GitHub that aren't in the workspace, to clone into it.

        Args:
            result: The result to add the items to.
            known: Repos in the workspace or its .repos file, which are listed already.

        Returns:
            None.
        """
        from stretch4_install.updaters.python_packages import github_repos
        self._clone_urls = {}
        try:
            gh = github_repos()
        except Exception as e:
            result.warnings.append(f"Couldn't reach GitHub, so available ROS 2 repos are not listed ({e}).")
            return
        known_lower = {n.lower() for n in known}
        ros_names = {n.lower() for n in self._expected}
        for r in gh:
            if r['name'].lower() in known_lower or not is_ros_repo(r, ros_names):
                continue
            key = f'clone:{r["name"]}'
            self._clone_urls[key] = r['url']
            result.items.append(UpdateItem(key=key, name=r['name'], status=STATUS_OPTIONAL, detail=r['description'],
                                           group=GROUP_AVAILABLE_GIT, action='Clone', needs_terminal=True))

    def _check_tag(self, result: CheckResult) -> CheckResult:
        """
        Check the workspace's repos against release tag self.tag.

        Each hello-robot repo in the .repos file should be checked out at the tag. Other
        repos (e.g. third-party forks) aren't tagged, so they're left on their .repos
        branch, and repos the .repos file doesn't list are left as they are.

        Args:
            result: The result so far, holding the workspace item and any warnings.

        Returns:
            The check result.
        """
        expected = self._expected
        present = {s['name']: s for s in gitutil.statuses(gitutil.repos_in(self.src))}
        tagged = {name: org_repo_name(spec.get('url', '')) for name, spec in expected.items()}
        tagged = {name: repo for name, repo in tagged.items() if repo}
        with ThreadPoolExecutor(max_workers=8) as pool:
            shas = dict(zip(tagged, pool.map(lambda n: remote_tag_sha(expected[n]['url'], self.tag), tagged)))

        for name, spec in expected.items():
            s = present.get(name)
            item = UpdateItem(key=name, name=name, status=STATUS_OK, group=GROUP_REPOS, available=self.tag,
                              installed=f'{s["branch"] or "@"} {s["sha"]}'.strip() if s else '',
                              needs_terminal=True)
            if name not in tagged:
                item.available = spec.get('version', '')
                if s:
                    item.status = STATUS_INFO
                    item.detail = f'not a {GITHUB_ORG} repo, so not tagged: left as it is'
                else:
                    item.status, item.action = STATUS_MISSING, 'Clone'
                    item.detail = f'not a {GITHUB_ORG} repo, so not tagged: cloned at {item.available}'
                result.items.append(item)
                continue
            reachable, sha = shas[name]
            if not reachable:
                item.status = STATUS_ERROR
                item.detail = f'could not reach {spec["url"]}'
                result.complete = False
            elif not sha:
                item.status = STATUS_ERROR
                item.detail = f'{tagged[name]} has no tag {self.tag}'
            elif s is None:
                item.status, item.action = STATUS_MISSING, 'Clone'
                item.detail = f'in {REPOS_FILE} but not in the workspace'
            else:
                _, head = gitutil.git(s['path'], 'rev-parse', 'HEAD')
                if head != sha:
                    item.status, item.action = STATUS_UPDATE, 'Checkout'
                    if s['dirty']:
                        item.detail = 'uncommitted changes'
            result.items.append(item)

        for name, s in present.items():
            if name not in expected:
                result.items.append(UpdateItem(
                    key=name, name=name, status=STATUS_INFO, group=GROUP_REPOS,
                    installed=f'{s["branch"] or "@"} {s["sha"]}'.strip(),
                    detail=f'not in {REPOS_FILE}: left as it is'))
        return result

    def install_notes(self, items: list[UpdateItem]) -> list[str]:
        """
        Warn that the install uses sudo and takes a while.

        Args:
            items: The items about to be installed.

        Returns:
            Lines to show before the confirmation prompt.
        """
        if any(i.key == WORKSPACE_KEY for i in items):
            return ['Creating the workspace installs apt packages (sudo) and builds it; this takes a while.']
        return ['ROS dependencies are installed with rosdep (sudo), then the workspace is rebuilt; '
                'this takes a while.']

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Create the workspace, or clone and pull its repos, then install dependencies and rebuild.

        Repos at a release tag are checked out on their .repos branch before the pull. With
        a tag, moves the repos to that release instead (see _apply_tag()), including right
        after creating the workspace. With undo_tag, returns them to where they were before.

        Args:
            items: Items from the latest check() to install.
            log: Called with each line of progress output.

        Returns:
            True if every step succeeded.
        """
        if self.undo_tag:
            paths = {os.path.basename(p): p for p in self._undo_records()}
            # Try every repo, even after one fails
            returned = [tag_undo.restore(paths[i.name], log) for i in items]
            if not all(returned):
                log('Not rebuilding: a repo was not returned to where it was.')
                return False
            return self._rebuild_and_forget([paths[i.name] for i in items], log)
        if any(i.key == WORKSPACE_KEY for i in items):
            script = factory_os_dir() / 'stretch_create_ament_workspace.sh'
            cmd = ['bash', str(script), '-w', self.ws]
            # stretch_install_new_user collects every tool's log in its own log folder
            if os.environ.get('STRETCH_INSTALL_LOGDIR'):
                cmd += ['-l', os.environ['STRETCH_INSTALL_LOGDIR']]
            created = run_command(cmd, log, interactive=True)
            if not created or not self.tag:
                return created
            # The new workspace has each repo's .repos branch: move them to the release
            items = self.check().pending()
        if self.tag:
            return self._apply_tag(items, log)

        ok = True
        expected = read_repos_file(self.repos_file) if os.path.isfile(self.repos_file) else {}
        for item in items:
            path = os.path.join(self.src, item.name)
            if item.action == 'Checkout':
                # Back from a release tag to the repo's branch, then pull it as usual
                ok &= run_command(['git', 'checkout', item.available], log, cwd=path, env=gitutil.GIT_ENV)
                ok &= run_command(['git', 'pull', '--ff-only'], log, cwd=path, env=gitutil.GIT_ENV)
                ok &= run_command(['git', 'submodule', 'update', '--init', '--recursive'], log, cwd=path,
                                  env=gitutil.GIT_ENV)
            elif item.key in self._clone_urls:
                # A ROS 2 repo from GitHub, at its default branch
                ok &= run_command(['git', 'clone', '--recurse-submodules', self._clone_urls[item.key], path], log,
                                  env=gitutil.GIT_ENV)
            elif item.action == 'Clone':
                spec = expected[item.name]
                cmd = ['git', 'clone', '--recurse-submodules', spec['url'], path]
                if spec.get('version'):
                    cmd[2:2] = ['--branch', spec['version']]
                ok &= run_command(cmd, log, env=gitutil.GIT_ENV)
            else:
                ok &= run_command(['git', 'pull', '--ff-only'], log, cwd=path, env=gitutil.GIT_ENV)
                ok &= run_command(['git', 'submodule', 'update', '--init', '--recursive'], log, cwd=path,
                                  env=gitutil.GIT_ENV)
        if not ok:
            log('Not rebuilding: a repo failed to update.')
            return False
        # Repos moved off a release have nothing left to undo
        return self._rebuild_and_forget([os.path.join(self.src, i.name) for i in items if i.action == 'Checkout'], log)

    def _rebuild_and_forget(self, paths: list[str], log: Log) -> bool:
        """
        Rebuild the workspace, then drop the --undo_tag records of repos no longer at a release.

        Args:
            paths: Those repos.
            log: Called with each line of progress output.

        Returns:
            True if the rebuild succeeded. Otherwise the records are kept, so undoing again
            retries it.
        """
        if not self.rebuild(log):
            return False
        for path in paths:
            tag_undo.forget(path)
        return True

    def _apply_tag(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Clone or check out the given repos at release tag self.tag, then rebuild.

        Args:
            items: Items from the latest _check_tag() to install.
            log: Called with each line of progress output.

        Returns:
            True if every repo moved to the release and the rebuild succeeded.
        """
        ok = True
        for item in items:
            path = os.path.join(self.src, item.name)
            spec = self._expected[item.name]
            if item.action == 'Clone':
                # item.available is the tag, or the .repos branch of a repo that isn't tagged
                ok &= run_command(['git', 'clone', '--recurse-submodules', '--branch', item.available, spec['url'],
                                   path], log, env=gitutil.GIT_ENV)
            elif item.action == 'Checkout':
                ok &= run_command(['git', 'fetch', 'origin', 'tag', self.tag, '--no-tags'], log, cwd=path,
                                  env=gitutil.GIT_ENV)
                tag_undo.record(path, self.tag, self.name, log)
                ok &= run_command(['git', '-c', 'advice.detachedHead=false', 'checkout', self.tag], log, cwd=path,
                                  env=gitutil.GIT_ENV)
                ok &= run_command(['git', 'submodule', 'update', '--init', '--recursive'], log, cwd=path,
                                  env=gitutil.GIT_ENV)
        if not ok:
            log(f'Not rebuilding: a repo failed to move to {self.tag}.')
            return False
        return self.rebuild(log)

    def rebuild(self, log: Log) -> bool:
        """
        Install the workspace's ROS dependencies and rebuild it.

        Args:
            log: Called with each line of progress output.

        Returns:
            True if rosdep and colcon both succeeded.
        """
        ws = shlex.quote(self.ws)
        # The rosdep flags match stretch_create_ament_workspace.sh
        script = (f'source /opt/ros/{ROS_DISTRO}/setup.bash && cd {ws} && '
                  f'rosdep install --rosdistro={ROS_DISTRO} -iy --from-paths src && '
                  'colcon build --symlink-install')
        env = dict(os.environ, COLCON_EXTENSION_BLOCKLIST='colcon_core.event_handler.desktop_notification')
        return run_command(['bash', '-c', script], log, env=env, interactive=True)


def main() -> int:
    """
    Entry point of stretch_update_ros_workspace.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.base import run_cli
    return run_cli(RosWorkspaceUpdater())
