"""stretch_install_system: the computer's setup for the robot, i.e. its network, firewall, lidar data and disk."""

from __future__ import annotations

import errno
import json
import os
import re
import select
import shutil
import socket
import subprocess
import time
from pathlib import Path

from stretch4_install import ufw_rules
from stretch4_install.paths import factory_os_dir
from stretch4_install.updaters.base import (
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_UPDATE,
    CheckResult,
    Log,
    UpdateItem,
    Updater,
    run_command,
)

PROC_SYS = '/proc/sys'
UFW_CONF = '/etc/ufw/ufw.conf'
UFW_DEFAULTS = '/etc/default/ufw'
SUDOERS_FILE = 'hello_sudoers'

MIN_FREE_DISK_GB = 5
LIDAR_LISTEN_S = 2.0

GROUP_NETWORK = 'Network'
GROUP_LIDARS = 'Lidars'
GROUP_COMPUTER = 'Computer'

KEY_UDP_BUFFER = 'udp_buffer'
KEY_ARP = 'arp'
KEY_ROUTES = 'routes'
KEY_FIREWALL = 'firewall'
KEY_FIREWALL_ACCESS = 'firewall_access'

# The sysctl files in factory/<release> behind each item
SYSCTL_FILES = {KEY_UDP_BUFFER: '90-hesai.conf', KEY_ARP: '90-stretch-arp.conf'}


def _run(*cmd: str) -> str | None:
    """
    Run a read-only command.

    Args:
        *cmd: The command and its arguments.

    Returns:
        Its output, or None if it failed.
    """
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                             env=dict(os.environ, LC_ALL='C'))
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


def _run_json(*cmd: str) -> list[dict]:
    """
    Run a read-only `ip -j` command.

    Args:
        *cmd: The command and its arguments.

    Returns:
        The decoded output, empty if the command failed.
    """
    try:
        return json.loads(_run(*cmd) or '[]')
    except json.JSONDecodeError:
        return []


def read_setting(path: str, name: str) -> str | None:
    """
    Read a NAME=value setting of a ufw config file. Unlike ufw's rules, these don't need root.

    Args:
        path: The file.
        name: The setting.

    Returns:
        The value without quotes, or None if it isn't set.
    """
    try:
        text = Path(path).read_text()
    except OSError:
        return None
    m = re.search(rf'^\s*{name}\s*=\s*"?([^"\s#]*)', text, re.M)
    return m.group(1) if m else None


def parse_sysctl(text: str) -> dict[str, str]:
    """
    Parse a sysctl.d file.

    Args:
        text: The file's content.

    Returns:
        A mapping from each kernel setting to its value.
    """
    settings = {}
    for line in text.splitlines():
        name, sep, value = line.partition('=')
        if sep and not line.lstrip().startswith(('#', ';')):
            settings[name.strip()] = value.strip()
    return settings


def ufw_added_rules() -> str | None:
    """
    List the firewall's rules. Only root can, so this needs the sudoers file, or a recent sudo.

    Returns:
        The output of `ufw show added`, or None if it would need a password.
    """
    return _run('sudo', '-n', 'ufw', 'show', 'added')


def lidar_streams(ip: str, port: int, timeout: float = LIDAR_LISTEN_S) -> bool | None:
    """
    Listen for a lidar's point cloud packets.

    The port is bound without SO_REUSEADDR, so this can't take packets from a running driver.

    Args:
        ip: The lidar's address.
        port: The UDP port it sends to.
        timeout: How long to listen, in seconds.

    Returns:
        Whether a packet arrived, or None if another program is using the port.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.bind(('0.0.0.0', port))
        except OSError as e:
            if e.errno == errno.EADDRINUSE:
                return None
            raise
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            if select.select([sock], [], [], remaining)[0] and sock.recvfrom(2048)[1][0] == ip:
                return True
    return False


class SystemUpdater(Updater):
    """Checks that the computer is still set up the way the install scripts leave it, and repairs it."""

    name = 'system'
    command = 'stretch_install_system'
    title = 'System Setup'
    description = ("Check and repair the computer's setup for the robot: kernel network settings, routes to the "
                   'lidars and Jetson, and the firewall. Also checks that the lidars are streaming and that '
                   'there is free disk space.')

    def __init__(self) -> None:
        """
        Initialize the updater, reading the robot's IP addresses from the firewall script.

        Returns:
            None.
        """
        super().__init__()
        self.factory_dir = factory_os_dir()
        self.firewall_script = self.factory_dir / 'stretch_configure_firewall.sh'
        self.script = self.firewall_script.read_text()
        self.network = ufw_rules.script_variables(self.script)
        self.interface: str | None = None
        self.wrong_routes: list[str] = []

    def check(self) -> CheckResult:
        """
        Compare the computer with what the install scripts set up. Changes nothing.

        Returns:
            The check result.
        """
        self.interface = self._internal_interface()
        result = CheckResult()
        result.items.append(self._check_sysctl(KEY_UDP_BUFFER, 'UDP receive buffer for the lidars'))
        result.items.append(self._check_sysctl(KEY_ARP, 'ARP settings of the internal network'))
        result.items.append(self._check_routes())
        result.items.extend(self._check_firewall())
        result.items.extend(self._check_lidars())
        result.items.append(self._check_disk())
        return result

    def _internal_interface(self) -> str | None:
        """
        Find the Ethernet interface of the internal network.

        Returns:
            The interface holding the robot's internal address, or None.
        """
        for iface in _run_json('ip', '-j', '-4', 'addr'):
            if any(a.get('local') == self.network['NUC_IP'] for a in iface.get('addr_info', [])):
                return iface['ifname']
        return None

    def _check_sysctl(self, key: str, name: str) -> UpdateItem:
        """
        Compare the running kernel's settings with one of the installer's sysctl files.

        Args:
            key: A key of SYSCTL_FILES.
            name: The item's name.

        Returns:
            The item.
        """
        item = UpdateItem(key=key, name=name, status=STATUS_OK, group=GROUP_NETWORK, needs_terminal=True)
        wrong = []
        for setting, wanted in parse_sysctl((self.factory_dir / SYSCTL_FILES[key]).read_text()).items():
            try:
                current = Path(PROC_SYS, *setting.split('.')).read_text().strip()
            except OSError:
                current = 'unset'
            # The buffer is a limit, so a larger one is fine
            ok = current.isdigit() and int(current) >= int(wanted) if key == KEY_UDP_BUFFER else current == wanted
            if not ok:
                wrong.append(f'{setting} is {current}, should be {wanted}')
        if wrong:
            item.status, item.action, item.detail = STATUS_UPDATE, 'Apply', '; '.join(wrong)
        return item

    def _check_routes(self) -> UpdateItem:
        """
        Check that traffic to the lidars and Jetson leaves on the internal network, not on Wi-Fi.

        Returns:
            The item.
        """
        item = UpdateItem(key=KEY_ROUTES, name='Routes to the lidars and Jetson', status=STATUS_OK,
                          group=GROUP_NETWORK, needs_terminal=True)
        self.wrong_routes = []
        if self.interface is None:
            item.status = STATUS_ERROR
            item.detail = (f'no network interface has the address {self.network["NUC_IP"]}: is the internal '
                           'Ethernet connection up?')
            return item
        wrong = []
        for label, key in (('right lidar', 'RIGHT_LIDAR_IP'), ('left lidar', 'LEFT_LIDAR_IP'),
                           ('Jetson', 'JETSON_IP')):
            ip = self.network[key]
            route = _run_json('ip', '-j', 'route', 'get', ip)
            device = route[0].get('dev') if route else None
            if device != self.interface:
                self.wrong_routes.append(ip)
                wrong.append(f'{label} ({ip}) goes through {device or "nothing"} instead of {self.interface}')
        if wrong:
            item.status, item.action, item.detail = STATUS_UPDATE, 'Apply', '; '.join(wrong)
        return item

    def _check_firewall(self) -> list[UpdateItem]:
        """
        Check that ufw lets in the traffic that stretch_configure_firewall.sh allows.

        Returns:
            The firewall item, preceded by one for the sudoers file when the rules can't be read.
        """
        item = UpdateItem(key=KEY_FIREWALL, name='Firewall (ufw)', status=STATUS_OK, installed='on',
                          group=GROUP_NETWORK, needs_terminal=True)
        if (read_setting(UFW_CONF, 'ENABLED') or '').lower() != 'yes':
            item.status, item.installed, item.action = STATUS_MISSING, 'off', 'Turn on'
            item.detail = 'turning it on blocks incoming connections to ports that Stretch does not use'
            return [item]

        added = ufw_added_rules()
        if added is None:
            item.status, item.detail = STATUS_INFO, 'rules not checked: only root can read them'
            access = UpdateItem(key=KEY_FIREWALL_ACCESS, name='Permission to list the firewall rules',
                                status=STATUS_MISSING, group=GROUP_NETWORK, action='Install', needs_terminal=True,
                                detail=f'needed to check the firewall; install it once with {self.command}')
            return [access, item]

        try:
            whitelist = ufw_rules.parse_whitelist(self.script, self.interface or '')
        except ValueError as e:
            item.status, item.detail = STATUS_ERROR, f'{self.firewall_script.name}: {e}'
            return [item]
        rules = ufw_rules.parse_show_added(added, ufw_rules.load_app_profiles())
        if self.interface is None:
            # Their interface isn't known; the routes item reports that problem
            whitelist = [needed for needed in whitelist if needed.interface is None]
        default_allow = read_setting(UFW_DEFAULTS, 'DEFAULT_INPUT_POLICY') == 'ACCEPT'
        missing, denied = [], []
        for needed in whitelist:
            match = ufw_rules.first_match(needed, rules)
            text = f'{needed.comment.removeprefix("Stretch: ")} ({needed})'
            if match is None and not default_allow:
                missing.append(text)
            elif match is not None and match.action not in ('allow', 'limit'):
                denied.append(text)
        if missing:
            item.status, item.action = STATUS_UPDATE, 'Install'
            item.detail = 'blocks ' + ', '.join(missing)
        if denied:
            # ufw applies the first rule that matches, so adding the whitelist again wouldn't help
            item.status, item.action = STATUS_ERROR, ''
            item.detail = (f'a deny rule blocks {", ".join(denied)}: find it with "sudo ufw status numbered" and '
                           'delete it' + (f'. Also blocks {", ".join(missing)}' if missing else ''))
        return [item]

    def _check_lidars(self) -> list[UpdateItem]:
        """
        Check that each lidar's point cloud reaches this computer.

        Returns:
            One item per lidar; none without the internal network, which the routes item reports.
        """
        if self.interface is None:
            return []
        items = []
        for side in ('right', 'left'):
            ip = self.network[f'{side.upper()}_LIDAR_IP']
            port = int(self.network[f'{side.upper()}_LIDAR_UDP_PORT'])
            item = UpdateItem(key=f'{side}_lidar', name=f'{side.capitalize()} lidar ({ip})', status=STATUS_OK,
                              installed='streaming', group=GROUP_LIDARS)
            try:
                streaming = lidar_streams(ip, port)
            except OSError as e:
                item.status, item.installed, item.detail = STATUS_ERROR, '', f'could not listen on UDP port {port}: {e}'
            else:
                if streaming is None:
                    item.status, item.installed = STATUS_INFO, ''
                    item.detail = f'not checked: UDP port {port} is in use, e.g. by a running lidar driver'
                elif not streaming:
                    item.status, item.installed = STATUS_ERROR, 'not streaming'
                    answers = _run('ping', '-c', '1', '-W', '1', ip) is not None
                    item.detail = (f'it answers pings, but no data arrives on UDP port {port}: check the firewall'
                                   if answers else 'it does not answer pings: check its power and Ethernet cable')
            items.append(item)
        return items

    def _check_disk(self) -> UpdateItem:
        """
        Check the disk holding the home folder has free space.

        Returns:
            The item.
        """
        usage = shutil.disk_usage(os.path.expanduser('~'))
        free_gb = usage.free / 1e9
        item = UpdateItem(key='disk', name='Disk space', status=STATUS_OK, group=GROUP_COMPUTER,
                          installed=f'{free_gb:.0f} GB free of {usage.total / 1e9:.0f} GB')
        if free_gb < MIN_FREE_DISK_GB:
            item.status = STATUS_ERROR
            item.detail = f'less than {MIN_FREE_DISK_GB} GB: logs, calibrations and updates may fail to save'
        return item

    def install_notes(self, items: list[UpdateItem]) -> list[str]:
        """
        Warn about sudo, and what turning on the firewall does.

        Args:
            items: The items about to be installed.

        Returns:
            Lines to show before the confirmation prompt.
        """
        notes = ['System settings are changed with sudo.']
        if any(i.key == KEY_FIREWALL for i in items):
            notes.append('The firewall is turned on, and blocks incoming connections to ports that Stretch does not '
                         'use. Rules you added are kept.')
        if any(i.key == KEY_ROUTES for i in items):
            notes.append('The internal Ethernet connection restarts, which interrupts the lidars and Jetson briefly.')
        return notes

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Repair the given parts of the setup.

        Args:
            items: Items from the latest check() to install.
            log: Called with each line of progress output.

        Returns:
            True if every repair succeeded.
        """
        ok = True
        for item in items:
            if item.key in SYSCTL_FILES:
                target = f'/etc/sysctl.d/{SYSCTL_FILES[item.key]}'
                commands = [['install', '-m', '644', str(self.factory_dir / SYSCTL_FILES[item.key]), target],
                            ['sysctl', '-p', target]]
            elif item.key == KEY_ROUTES:
                ok &= self._repair_routes(log)
                continue
            elif item.key == KEY_FIREWALL_ACCESS:
                ok &= self._install_sudoers(log)
                continue
            elif item.key == KEY_FIREWALL:
                # With the firewall on, checking it needs permission to list its rules
                ok &= self._install_sudoers(log)
                # The script runs sudo itself
                ok &= run_command(['bash', str(self.firewall_script),
                                   *(['-i', self.interface] if self.interface else [])], log, interactive=True)
                continue
            else:
                continue
            # all() stops at the first command that fails
            ok &= all(run_command(['sudo', *command], log, interactive=True) for command in commands)
        return ok

    def _install_sudoers(self, log: Log) -> bool:
        """
        Install the sudoers file that lets users list the firewall's rules without a password.

        Args:
            log: Called with each line of progress output.

        Returns:
            True if it was installed.
        """
        source = str(self.factory_dir / SUDOERS_FILE)
        # A broken sudoers file would disable sudo, so check it first
        return (run_command(['sudo', 'visudo', '-cf', source], log, interactive=True)
                and run_command(['sudo', 'install', '-m', '440', source, f'/etc/sudoers.d/{SUDOERS_FILE}'], log,
                                interactive=True))

    def _repair_routes(self, log: Log) -> bool:
        """
        Add the missing routes to the internal network's NetworkManager connection.

        Args:
            log: Called with each line of progress output.

        Returns:
            True if every device is now reached through the internal network.
        """
        assert self.interface is not None    # check() only offers this repair with an interface
        connection = (_run('nmcli', '-g', 'GENERAL.CONNECTION', 'device', 'show', self.interface) or '').strip()
        if not connection:
            log(f'NetworkManager has no connection on {self.interface}, so its routes were not changed.')
            return False
        saved = _run('nmcli', '-g', 'ipv4.routes', 'connection', 'show', connection) or ''
        commands = [['nmcli', 'connection', 'modify', connection, '+ipv4.routes', f'{ip}/32']
                    for ip in self.wrong_routes if f'{ip}/32' not in saved]
        # Not `nmcli device reapply`: saving through netplan can rewrite connection.interface-name, and
        # reapply then fails with "Can't reapply changes to 'connection.interface-name' setting"
        commands.append(['nmcli', 'connection', 'up', connection])
        if not all(run_command(['sudo', *command], log, interactive=True) for command in commands):
            return False
        result = self._check_routes()
        if result.status != STATUS_OK:
            log(f'The routes are still wrong: {result.detail}')
        return result.status == STATUS_OK


def main() -> int:
    """
    Entry point of stretch_install_system.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.base import run_cli
    return run_cli(SystemUpdater())
