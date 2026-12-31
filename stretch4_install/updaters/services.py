"""stretch_update_services: the robot's background services and system configuration."""

from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess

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

# The power service routes OS shutdown through the power board, which needs this firmware or newer
MIN_POWER_FIRMWARE = 'hello_pimu2_v0.1.38p13'

ZENOH_UNIT = 'stretch-ros2-zenoh-router.service'
ZENOH_UNIT_PATH = f'/etc/systemd/system/{ZENOH_UNIT}'
PTP_UNITS = ('lidar-ptp4l.service', 'lidar-phc2sys.service')
WIFI_SETUP_UNIT = 'stretch-wifi-setup.service'
# What stretch_install_wifi_setup.sh installs: file in factory/<release> -> installed path
WIFI_SETUP_FILES = {
    WIFI_SETUP_UNIT: f'/etc/systemd/system/{WIFI_SETUP_UNIT}',
    'wifi_setup/stretch_wifi_setup.py': '/usr/local/lib/stretch-wifi-setup/stretch_wifi_setup.py',
    'wifi_setup/index.html': '/usr/local/lib/stretch-wifi-setup/index.html',
}

# Exit codes of stretch_power_config.sh --status
POWER_APPLIED, POWER_NOT_APPLIED, POWER_OUTDATED = 0, 3, 4

GROUP_USER = 'User services'
GROUP_SYSTEM = 'System services'

KEY_SERVER = 'stretch_body_server'
KEY_TRAY = 'stretch_tray'
KEY_ZENOH = 'zenoh_router'
KEY_PTP = 'lidar_ptp'
KEY_WIFI_SETUP = 'wifi_setup'
KEY_POWER = 'power_config'
KEY_POWER_FIRMWARE = 'power_firmware'

# Action of an item whose service is installed and enabled but not running
ACTION_START = 'Start'


def parse_firmware_version(version: str) -> tuple[int, int, int, int] | None:
    """
    Extract the comparable part of a firmware version string.

    Accepts the device-name spellings the boards and releases use
    (hello-pimu2.v0.1.38p13, hello_pimu2.v0.1.38p13, hello_pimu2_v0.1.38p13).

    Args:
        version: The firmware version string.

    Returns:
        (protocol, major, minor, bugfix), ordered as stretch4_body's FirmwareVersion
        compares them, or None if the string has no version.
    """
    m = re.search(r'v(\d+)\.(\d+)\.(\d+)p(\d+)', version or '')
    if not m:
        return None
    major, minor, bugfix, protocol = (int(g) for g in m.groups())
    return protocol, major, minor, bugfix


def _systemctl(*args: str, user: bool = False) -> tuple[int, str]:
    """
    Run a read-only systemctl query.

    Args:
        *args: The systemctl arguments.
        user: Query the user's service manager instead of the system's.

    Returns:
        A tuple of the exit status (-1 if systemctl could not run) and stripped stdout.
    """
    cmd = ['systemctl', *(['--user'] if user else []), *args]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        return res.returncode, res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return -1, ''


def user_manager_available() -> bool:
    """
    Whether this user's systemd instance can be reached (it can't from `sudo -u` or a bare SSH su).

    Returns:
        True if `systemctl --user` works.
    """
    code, _ = _systemctl('show-environment', user=True)
    return code == 0


def unit_state(unit: str, user: bool = False) -> tuple[str, str]:
    """
    Report whether a unit is enabled and running.

    Args:
        unit: The unit name.
        user: Query the user's service manager instead of the system's.

    Returns:
        A tuple of the is-enabled and is-active answers (e.g. 'enabled', 'active').
        is-enabled is 'not-found' when the unit is not installed.
    """
    _, enabled = _systemctl('is-enabled', unit, user=user)
    _, active = _systemctl('is-active', unit, user=user)
    return enabled or 'not-found', active or 'unknown'


def graphical_session_active() -> bool:
    """
    Whether this user has a desktop session, which the Stretch tray needs to run.

    Returns:
        True if the user's graphical-session.target is active.
    """
    _, active = _systemctl('is-active', 'graphical-session.target', user=True)
    return active == 'active'


def start_command(units: list[str] | tuple[str, ...], user: bool = False) -> str:
    """
    The command that starts installed units, shown to the user.

    Args:
        units: The unit names.
        user: The units are the user's services instead of system services.

    Returns:
        The command line.
    """
    return ('systemctl --user' if user else 'sudo systemctl') + ' restart ' + ' '.join(units)


def mark_not_running(item: UpdateItem, units: list[str] | tuple[str, ...], state: str, user: bool = False) -> None:
    """
    Report an installed and enabled service that isn't running, and offer to start it.

    STATUS_UPDATE makes --auto_install offer to start it, and makes stretch_system_check warn.

    Args:
        item: The service's item.
        units: The units that should be running.
        state: What systemctl is-active reports, e.g. 'inactive' or 'failed'.
        user: The units are the user's services instead of system services.

    Returns:
        None.
    """
    item.status = STATUS_UPDATE
    item.action = ACTION_START
    item.available = 'active'
    item.detail = (f'installed but {state}: start it with stretch_update_services or '
                   f'{start_command(units, user)}')


def start_units(units: list[str] | tuple[str, ...], log: Log, user: bool = False) -> bool:
    """
    Start installed units, clearing a failed state that would block the start.

    Args:
        units: The unit names.
        log: Called with each line of progress output.
        user: The units are the user's services instead of system services.

    Returns:
        True if every unit started.
    """
    prefix = ['systemctl', '--user'] if user else ['sudo', 'systemctl']
    # A unit that hit its start limit refuses to start until reset-failed; it fails harmlessly otherwise
    run_command([*prefix, 'reset-failed', *units], lambda _line: None, interactive=not user)
    if not run_command([*prefix, 'restart', *units], log, interactive=not user):
        return False
    inactive = [u for u in units if unit_state(u, user=user)[1] != 'active']
    for unit in inactive:
        log(f'{unit} did not stay running: see {"systemctl --user" if user else "systemctl"} status {unit}')
    return not inactive


def render_zenoh_unit(user: str, home: str) -> str:
    """
    Render the zenoh router unit as stretch_install_zenoh_router.sh installs it.

    Args:
        user: The user the router runs as.
        home: That user's home directory.

    Returns:
        The unit file's content.
    """
    template = (factory_os_dir() / ZENOH_UNIT).read_text()
    return template.replace('__USER__', user).replace('__USER_HOME__', home)


def _same_content(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    """
    Compare two files.

    Args:
        a: Path of one file.
        b: Path of the other.

    Returns:
        True if both can be read and hold the same bytes.
    """
    try:
        with open(a, 'rb') as file_a, open(b, 'rb') as file_b:
            return file_a.read() == file_b.read()
    except OSError:
        return False


class ServicesUpdater(Updater):
    """Installs the robot's background services and power configuration, and starts stopped services."""

    name = 'services'
    command = 'stretch_update_services'
    title = 'Services'
    description = ('Install and update the robot\'s background services: the Stretch Body Server daemon, the '
                   'Stretch tray, the ROS 2 zenoh router, lidar PTP time sync, the Wi-Fi setup access point and the '
                   'robot power configuration. '
                   'Services that are installed but not running are started.')

    def __init__(self) -> None:
        """
        Initialize the updater.

        Returns:
            None.
        """
        super().__init__()
        self.user = getpass.getuser()
        self.home = os.path.expanduser('~')
        self.power_script = factory_os_dir() / 'stretch_power_config.sh'
        self.zenoh_script = factory_os_dir() / 'stretch_install_zenoh_router.sh'
        self.wifi_setup_script = factory_os_dir() / 'stretch_install_wifi_setup.sh'
        self._power_firmware_ok = True

    def check(self) -> CheckResult:
        """
        Check each service is installed, enabled and current, and that the power board
        firmware supports the power configuration.

        Returns:
            The check result.
        """
        result = CheckResult()
        if user_manager_available():
            result.items.append(self._check_user_service(KEY_SERVER, 'Stretch Body Server daemon',
                                                         'stretch_body_server.service', 'stretch_body_server'))
            result.items.append(self._check_user_service(KEY_TRAY, 'Stretch tray', 'stretch_tray.service',
                                                         'stretch_tray'))
        else:
            result.warnings.append("This user's systemd session can't be reached (e.g. running under sudo -u), "
                                   'so the Stretch Body Server daemon and tray were not checked. '
                                   'Log in as this user and run stretch_update_services.')
            result.complete = False
        result.items.append(self._check_zenoh())
        result.items.append(self._check_ptp())
        result.items.append(self._check_wifi_setup())
        result.items.extend(self._check_power(result))
        return result

    def _check_user_service(self, key: str, label: str, unit: str, tool: str) -> UpdateItem:
        """
        Check a per-user systemd service installed by a Stretch tool.

        Args:
            key: Item key.
            label: Name shown to the user.
            unit: The user unit name.
            tool: The command that installs it.

        Returns:
            The item.
        """
        item = UpdateItem(key=key, name=label, status=STATUS_OK, group=GROUP_USER)
        enabled, active = unit_state(unit, user=True)
        item.installed = f'{enabled}, {active}'
        if enabled == 'enabled':
            if active != 'active':
                if key == KEY_TRAY and not graphical_session_active():
                    # The tray runs only in a desktop session, e.g. not over SSH
                    item.status = STATUS_INFO
                    item.detail = 'starts with the desktop session'
                else:
                    mark_not_running(item, (unit,), active, user=True)
            return item
        if shutil.which(tool) is None:
            item.status = STATUS_ERROR
            item.installed = 'not installed'
            item.detail = f'{tool} not found: install the Python packages first (stretch_update_python_packages)'
            return item
        item.status = STATUS_MISSING
        item.installed = 'not installed'
        item.action = 'Install'
        return item

    def _check_zenoh(self) -> UpdateItem:
        """
        Check the system-wide zenoh router unit is installed, current and enabled.

        Returns:
            The item.
        """
        item = UpdateItem(key=KEY_ZENOH, name='ROS 2 zenoh router', status=STATUS_OK, group=GROUP_SYSTEM,
                          needs_terminal=True)
        try:
            installed = open(ZENOH_UNIT_PATH).read()
        except OSError:
            installed = None
        enabled, active = unit_state(ZENOH_UNIT)
        item.installed = 'not installed' if installed is None else f'{enabled}, {active}'

        if installed is not None:
            owner = re.search(r'^User=(\S+)', installed, re.M)
            if owner and owner.group(1) != self.user:
                # One router serves every user; another user's install is fine, if it runs
                if enabled == 'enabled' and active != 'active':
                    mark_not_running(item, (ZENOH_UNIT,), active)
                    item.detail += f' (it runs as {owner.group(1)})'
                else:
                    item.detail = f'runs as {owner.group(1)}'
                return item

        if not os.path.isfile(os.path.join(self.home, 'ament_ws', 'install', 'setup.bash')):
            item.status = STATUS_INFO if installed is None else STATUS_ERROR
            item.detail = 'needs the ROS 2 workspace: run stretch_update_ros_workspace first'
            return item

        if installed is None:
            item.status = STATUS_MISSING
        elif installed != render_zenoh_unit(self.user, self.home):
            item.status = STATUS_UPDATE
            item.detail = 'unit file differs from the current version'
        elif enabled != 'enabled':
            item.status = STATUS_UPDATE
            item.detail = 'installed but not enabled'
        elif active != 'active':
            mark_not_running(item, (ZENOH_UNIT,), active)
            return item
        if item.status != STATUS_OK:
            item.action = 'Install'
        return item

    def _check_ptp(self) -> UpdateItem:
        """
        Check the lidar PTP grandmaster services are installed and enabled.

        Returns:
            The item.
        """
        item = UpdateItem(key=KEY_PTP, name='Lidar PTP time sync', status=STATUS_OK, group=GROUP_SYSTEM,
                          needs_terminal=True)
        states = {u: unit_state(u) for u in PTP_UNITS}
        item.installed = ', '.join(f'{u.split(".")[0]}: {e}/{a}' for u, (e, a) in states.items())
        if all(e == 'enabled' for e, _ in states.values()):
            stopped = [u for u, (_, a) in states.items() if a != 'active']
            if stopped:
                mark_not_running(item, PTP_UNITS, '/'.join(sorted({states[u][1] for u in stopped})))
                item.detail += ' (REx_ptp_manager --status shows why it stopped)'
            return item
        if shutil.which('REx_ptp_manager') is None:
            item.status = STATUS_ERROR
            item.detail = 'REx_ptp_manager not found: install the Python packages first'
            return item
        item.status = STATUS_MISSING if all(e == 'not-found' for e, _ in states.values()) else STATUS_UPDATE
        item.action = 'Install'
        return item

    def _check_wifi_setup(self) -> UpdateItem:
        """
        Check the Wi-Fi setup service is installed and current. Disabling it is the user's choice, so
        a disabled one is only reported.

        Returns:
            The item.
        """
        item = UpdateItem(key=KEY_WIFI_SETUP, name='Wi-Fi setup access point', status=STATUS_OK, group=GROUP_SYSTEM,
                          needs_terminal=True)
        if not os.path.exists(WIFI_SETUP_FILES[WIFI_SETUP_UNIT]):
            item.status, item.installed, item.action = STATUS_MISSING, 'not installed', 'Install'
            return item
        enabled, active = unit_state(WIFI_SETUP_UNIT)
        item.installed = f'{enabled}, {active}'
        if enabled != 'enabled':
            item.status = STATUS_INFO
            item.detail = f'turned off: turn it on with sudo systemctl enable --now {WIFI_SETUP_UNIT}'
        elif not all(_same_content(factory_os_dir() / name, path) for name, path in WIFI_SETUP_FILES.items()):
            item.status, item.action = STATUS_UPDATE, 'Install'
            item.detail = 'installed files differ from the current version'
        elif active != 'active':
            mark_not_running(item, (WIFI_SETUP_UNIT,), active)
        return item

    def _check_power(self, result: CheckResult) -> list[UpdateItem]:
        """
        Check the robot power configuration, and that the power board firmware supports it.

        Args:
            result: The check result, for warnings.

        Returns:
            The power configuration item, preceded by an error item when the power board
            firmware is too old.
        """
        items = []
        item = UpdateItem(key=KEY_POWER, name='Robot power configuration', status=STATUS_OK, group=GROUP_SYSTEM,
                          needs_terminal=True)
        try:
            res = subprocess.run(['bash', str(self.power_script), '--status'], capture_output=True, text=True,
                                 timeout=10, stdin=subprocess.DEVNULL)
            code, state = res.returncode, res.stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:
            code, state = -1, str(e)
        item.installed = state
        if code == POWER_NOT_APPLIED:
            item.status, item.action = STATUS_MISSING, 'Install'
        elif code == POWER_OUTDATED:
            item.status, item.action = STATUS_UPDATE, 'Install'
        elif code != POWER_APPLIED:
            item.status = STATUS_ERROR
            item.detail = f'could not read the power configuration ({state or code})'

        firmware = self._check_power_firmware(result)
        self._power_firmware_ok = firmware is None or firmware.status != STATUS_ERROR
        if firmware is not None:
            items.append(firmware)
            if not self._power_firmware_ok and item.action:
                # Applying it would route shutdown through a board that can't handle it
                item.status = STATUS_ERROR
                item.action = ''
                item.detail = 'blocked until the power board firmware is updated'
        items.append(item)
        return items

    def _check_power_firmware(self, result: CheckResult) -> UpdateItem | None:
        """
        Check the power board firmware is at least MIN_POWER_FIRMWARE.

        Args:
            result: The check result, for warnings.

        Returns:
            An item reporting the firmware, or None when there is no power board to check.
        """
        if not os.path.exists('/dev/hello-power-periph'):
            return None
        from stretch4_install.updaters.firmware import installed_version

        item = UpdateItem(key=KEY_POWER_FIRMWARE, name='Power board firmware (for power configuration)',
                          status=STATUS_OK, group=GROUP_SYSTEM, available=f'≥ {MIN_POWER_FIRMWARE}')
        version, err = installed_version('hello-power-periph')
        if err:
            result.warnings.append(f'Could not check the power board firmware: {err}')
            result.complete = False
            item.status = STATUS_INFO
            item.installed = 'unknown'
            return item
        item.installed = version or 'unknown'
        current, required = parse_firmware_version(version or ''), parse_firmware_version(MIN_POWER_FIRMWARE)
        if current is None or current < required:
            item.status = STATUS_ERROR
            item.detail = (f'the power service requires {MIN_POWER_FIRMWARE} or newer: '
                           'update it with stretch_update_firmware')
        return item

    @staticmethod
    def _units(key: str) -> tuple[str, ...]:
        """
        The systemd units behind an item.

        Args:
            key: The item's key.

        Returns:
            The unit names.
        """
        return {KEY_SERVER: ('stretch_body_server.service',), KEY_TRAY: ('stretch_tray.service',),
                KEY_ZENOH: (ZENOH_UNIT,), KEY_PTP: PTP_UNITS, KEY_WIFI_SETUP: (WIFI_SETUP_UNIT,)}[key]

    def install_notes(self, items: list[UpdateItem]) -> list[str]:
        """
        Warn about installs that need sudo or a new login.

        Args:
            items: The items about to be installed.

        Returns:
            Lines to show before the confirmation prompt.
        """
        notes = []
        if any(i.group == GROUP_SYSTEM for i in items):
            notes.append('System services are installed with sudo.')
        if any(i.key == KEY_POWER for i in items):
            notes.append('Log out and back in afterwards to see the Robot Power Off menu.')
        if any(i.key == KEY_WIFI_SETUP and i.action == 'Install' for i in items):
            notes.append('Stretch will broadcast a Wi-Fi access point for setup whenever it has no Wi-Fi connection.')
        stopped = [i.name for i in items if i.action == ACTION_START]
        if stopped:
            notes.append(f'Installed but not running, so they will be started: {", ".join(stopped)}.')
        return notes

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Install the given services.

        Args:
            items: Items from the latest check() to install.
            log: Called with each line of progress output.

        Returns:
            True if every install succeeded.
        """
        ok = True
        for item in items:
            if item.action == ACTION_START:
                ok &= start_units(self._units(item.key), log, user=item.group == GROUP_USER)
            elif item.key == KEY_SERVER:
                ok &= run_command(['stretch_body_server', '--daemon'], log)
                # Some stretch_body_server versions exit 0 without installing when the user isn't
                # in an active 'users' group, so check that the unit file was written
                unit = os.path.join(self.home, '.config', 'systemd', 'user', 'stretch_body_server.service')
                if not os.path.isfile(unit):
                    log(f"The Stretch Body Server service file was not created. Is {self.user} in the "
                        "'users' group (log out and back in after adding)?")
                    ok = False
            elif item.key == KEY_TRAY:
                ok &= run_command(['stretch_tray', '--install'], log)
            elif item.key == KEY_ZENOH:
                ok &= run_command(['bash', str(self.zenoh_script)], log, interactive=True)
            elif item.key == KEY_PTP:
                ok &= run_command(['REx_ptp_manager', '--install', '--yes'], log, interactive=True)
            elif item.key == KEY_WIFI_SETUP:
                ok &= run_command(['bash', str(self.wifi_setup_script)], log, interactive=True)
            elif item.key == KEY_POWER:
                if not self._power_firmware_ok:
                    log(f'Not applying the power configuration: the power board firmware is older than '
                        f'{MIN_POWER_FIRMWARE}. Run stretch_update_firmware first.')
                    ok = False
                    continue
                ok &= run_command(['sudo', 'bash', str(self.power_script), '--apply'], log, interactive=True)
        return ok


def main() -> int:
    """
    Entry point of stretch_update_services.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.base import run_cli
    return run_cli(ServicesUpdater())
