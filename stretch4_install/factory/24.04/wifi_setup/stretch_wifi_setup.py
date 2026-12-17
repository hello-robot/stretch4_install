#!/usr/bin/python3
"""
Wi-Fi setup service: lets a phone or laptop put Stretch on a Wi-Fi network.

While the robot isn't connected to Wi-Fi, this broadcasts a Wi-Fi access point. Joining it
opens a page (a captive portal) that lists the nearby networks and asks for a password,
which NetworkManager then uses to connect the robot.

The access point can be open, so the password is only accepted over HTTPS, with a certificate
the robot makes itself. Browsers warn about such a certificate, and the windows in which phones
open captive portals may refuse it. So the page first opens over HTTP, only to explain that.

Runs as root from stretch-wifi-setup.service. stretch_install_wifi_setup.sh copies this file
and index.html to /usr/local/lib/stretch-wifi-setup, so that root doesn't run code from a
user's home. It uses only the standard library, nmcli, iptables, dnsmasq and openssl.

The radio can't scan for networks or join one while it is an access point. So the networks
are scanned before the access point starts, and it stops to scan again, to try a password, and
every few minutes to let NetworkManager reconnect to a saved network that came back.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import shlex
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONFIG_PATH = '/etc/hello-robot/wifi_setup.conf'
FLEET_CONFIG_PATH = '/etc/hello-robot/hello-robot.conf'
INDEX_PATH = Path(__file__).resolve().parent / 'index.html'
# NetworkManager loads profiles from both; the ones in /run are gone after a reboot
PROFILES_DIR = '/etc/NetworkManager/system-connections'
RUNTIME_PROFILES_DIR = '/run/NetworkManager/system-connections'
PROFILE_PREFIX = 'stretch-wifi-'

AP_UUID = '5d0c3c0e-8f0b-4c0e-9a43-57c3a8a1f4e2'
AP_PROFILE = 'stretch-wifi-setup-ap.nmconnection'
# Apart from the robot's internal 192.168.1.x network and NetworkManager's 10.42.x.x sharing
AP_IP = '10.41.0.1'
AP_DHCP_RANGE = '10.41.0.10,10.41.0.200,1h'
# Not 80 and 443, which web teleop may hold. Those are redirected here, for the access point only
PORTAL_PORT, PORTAL_TLS_PORT = 8880, 8843
PORTAL_URL = f'http://{AP_IP}/'
CHAIN = 'STRETCH-WIFI-SETUP'

POLL_SECONDS = 5
START_RETRY_SECONDS = 60       # Wait after the access point failed to start
PORTAL_IDLE_SECONDS = 300      # The page counts as in use this long after its last request
REPLY_SECONDS = 1.5            # Lets the page receive its reply before the access point stops
SCAN_ATTEMPTS = 5
MAX_BODY_BYTES = 4096

EXIT_BAD_CONFIG = 2            # RestartPreventExitStatus in stretch-wifi-setup.service

# NetworkManager device states
NM_DISCONNECTED, NM_PREPARE, NM_ACTIVATED, NM_DEACTIVATING = 30, 40, 100, 110

# How a network is secured, as a NetworkManager key-mgmt
OPEN, OWE, WPA_PSK, SAE, UNSUPPORTED = 'none', 'owe', 'wpa-psk', 'sae', 'unsupported'

log = logging.getLogger('stretch_wifi_setup')


class SetupError(Exception):
    """The access point could not be started."""


# ==============================================================================
# Configuration
# ==============================================================================

@dataclass
class Config:
    """
    Settings from CONFIG_PATH.

    Attributes:
        ap_ssid: Name of the access point.
        ap_password: Its password, or empty for an open network.
        offline_seconds: How long the robot is without Wi-Fi before the access point starts.
        retry_minutes: How often the access point stops to try the saved networks again.
    """

    ap_ssid: str
    ap_password: str
    offline_seconds: float = 30
    retry_minutes: float = 5


def read_settings(path: str) -> dict[str, str]:
    """
    Read a file of KEY=VALUE lines. Values may be quoted.

    Args:
        path: The file.

    Returns:
        The settings; empty if the file can't be read.
    """
    settings = {}
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return {}
    for line in lines:
        key, sep, value = line.strip().partition('=')
        if not sep or key.startswith('#'):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '\'"':
            value = value[1:-1]
        settings[key.strip()] = value
    return settings


def load_config() -> Config:
    """
    Read the service's configuration.

    Returns:
        The configuration.

    Raises:
        ValueError: If a setting is invalid.
    """
    settings = read_settings(CONFIG_PATH)
    name = read_settings(FLEET_CONFIG_PATH).get('HELLO_FLEET_ID') or socket.gethostname()
    config = Config(ap_ssid=settings.get('AP_SSID') or f'{name}-setup',
                    ap_password=settings.get('AP_PASSWORD', ''),
                    offline_seconds=float(settings.get('OFFLINE_SECONDS') or Config.offline_seconds),
                    retry_minutes=float(settings.get('RETRY_MINUTES') or Config.retry_minutes))
    if len(config.ap_ssid.encode()) > 32:
        raise ValueError(f'AP_SSID is longer than 32 bytes: {config.ap_ssid}')
    if config.ap_password and password_problem(WPA_PSK, config.ap_password):
        raise ValueError('AP_PASSWORD must be 8 to 63 letters, digits or symbols')
    return config


# ==============================================================================
# NetworkManager
# ==============================================================================

@dataclass
class Device:
    """
    A Wi-Fi interface.

    Attributes:
        name: Interface name.
        state: NetworkManager's device state number.
        connection: UUID of its active connection profile, or empty.
        can_ap: Whether it can be an access point.
    """

    name: str
    state: int = 0
    connection: str = ''
    can_ap: bool = False


@dataclass
class Network:
    """
    A Wi-Fi network found by a scan.

    Attributes:
        ssid: Its name, as the raw bytes it broadcasts.
        signal: Signal strength, 0 to 100.
        key_mgmt: How it is secured: OPEN, OWE, WPA_PSK, SAE or UNSUPPORTED.
    """

    ssid: bytes
    signal: int
    key_mgmt: str


def run(*cmd: str, timeout: float = 30) -> subprocess.CompletedProcess:
    """
    Run a command and capture its output.

    Args:
        *cmd: The command and its arguments. Never put a Wi-Fi password in them: every user
            can read the arguments of running processes.
        timeout: Seconds to wait for it.

    Returns:
        The finished process; its returncode is -1 if it could not run or timed out.
    """
    env = dict(os.environ, LC_ALL='C.UTF-8')    # nmcli translates its output
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=timeout, env=env,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, -1, '', str(e))


def wifi_devices() -> list[Device]:
    """
    List the Wi-Fi interfaces and what they are doing.

    Returns:
        The devices; empty if NetworkManager isn't running.
    """
    res = run('nmcli', '-t', '-f', 'GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,GENERAL.CON-UUID,WIFI-PROPERTIES.AP',
              'device', 'show')
    devices = []
    for block in res.stdout.split('\n\n'):
        fields = dict(line.split(':', 1) for line in block.splitlines() if ':' in line)
        if fields.get('GENERAL.TYPE') != 'wifi':
            continue
        state = re.match(r'\d+', fields.get('GENERAL.STATE', ''))
        devices.append(Device(name=fields['GENERAL.DEVICE'], state=int(state.group()) if state else 0,
                              connection=fields.get('GENERAL.CON-UUID', ''),
                              can_ap=fields.get('WIFI-PROPERTIES.AP') == 'yes'))
    return devices


def has_saved_networks() -> bool:
    """
    Whether NetworkManager has a Wi-Fi network it would connect to by itself.

    Returns:
        True if it does.
    """
    res = run('nmcli', '-t', '-f', 'UUID,TYPE,AUTOCONNECT', 'connection', 'show')
    rows = [line.split(':') for line in res.stdout.splitlines()]
    return any(row[1:] == ['802-11-wireless', 'yes'] and row[0] != AP_UUID for row in rows)


def parse_security(security: str) -> str:
    """
    Translate nmcli's SECURITY column.

    Args:
        security: E.g. 'WPA2 WPA3', or empty for an open network.

    Returns:
        OPEN, OWE, WPA_PSK, SAE, or UNSUPPORTED for WEP and for enterprise networks, which
        need more than a password.
    """
    kinds = set(security.split()) - {'--'}
    if not kinds:
        return OPEN
    if '802.1X' in kinds:
        return UNSUPPORTED
    if kinds & {'WPA1', 'WPA2'}:
        return WPA_PSK
    if 'WPA3' in kinds:
        return SAE
    return OWE if kinds & {'OWE', 'OWE-TM'} else UNSUPPORTED


def parse_scan(output: str) -> list[Network]:
    """
    Parse `nmcli -t -f SSID-HEX,SIGNAL,SECURITY device wifi list`.

    Args:
        output: The command's output.

    Returns:
        One entry per network name, with its strongest access point, strongest first.
        Hidden networks are left out.
    """
    networks: dict[bytes, Network] = {}
    for line in output.splitlines():
        parts = line.split(':', 2)
        try:
            network = Network(bytes.fromhex(parts[0]), int(parts[1]), parse_security(parts[2]))
        except (ValueError, IndexError):
            continue
        known = networks.get(network.ssid)
        if network.ssid.strip(b'\0') and (known is None or network.signal > known.signal):
            networks[network.ssid] = network
    return sorted(networks.values(), key=lambda n: -n.signal)


def scan(iface: str, wanted: bytes | None = None) -> list[Network]:
    """
    Scan for nearby networks. The interface must not be an access point.

    Args:
        iface: The Wi-Fi interface.
        wanted: Keep scanning until this network is found, or None for any network.

    Returns:
        The networks found.
    """
    networks: list[Network] = []
    for attempt in range(SCAN_ATTEMPTS):
        if attempt:
            time.sleep(2)    # The first scans after the access point stops can come back empty
        res = run('nmcli', '-t', '-f', 'SSID-HEX,SIGNAL,SECURITY', 'device', 'wifi', 'list', 'ifname', iface,
                  '--rescan', 'yes')
        networks = parse_scan(res.stdout) or networks
        if any(wanted in (None, n.ssid) for n in networks):
            break
    return networks


def password_problem(key_mgmt: str, password: str) -> str:
    """
    Check a password can belong to a network, before trying it.

    Args:
        key_mgmt: How the network is secured.
        password: The password.

    Returns:
        What is wrong with it, or empty if nothing is.
    """
    if key_mgmt == WPA_PSK and not re.fullmatch(r'[ -~]{8,63}|[0-9a-fA-F]{64}', password):
        return 'Wi-Fi passwords have 8 to 63 letters, digits or symbols.'
    if key_mgmt == SAE and not (password.isprintable() and 1 <= len(password.encode()) <= 128):
        return 'Enter the Wi-Fi password.'
    return ''


def printable_ssid(ssid: bytes) -> str:
    """
    Decode a network name for showing. Anyone nearby can broadcast any bytes as a name.

    Args:
        ssid: The raw name.

    Returns:
        The name, with anything unprintable (line breaks included) replaced.
    """
    return ''.join(c if c.isprintable() else '�' for c in ssid.decode('utf-8', 'replace'))


def keyfile_value(text: str) -> str:
    """
    Escape a string for a NetworkManager profile, which would otherwise drop leading spaces.

    Args:
        text: The string, without line breaks.

    Returns:
        The escaped string.
    """
    return text.replace('\\', '\\\\').replace(' ', '\\s')


def render_profile(profile_uuid: str, name: str, ssid: bytes, key_mgmt: str, password: str, iface: str | None = None,
                   hidden: bool = False, access_point: bool = False) -> str:
    """
    Write a NetworkManager connection profile.

    Args:
        profile_uuid: The profile's UUID.
        name: The profile's name, shown in Ubuntu's settings.
        ssid: The network's name.
        key_mgmt: How the network is secured.
        password: The network's password; ignored if it has none.
        iface: Restrict the profile to this interface, or None for any.
        hidden: Whether the network hides its name, so it has to be probed for.
        access_point: Create the network instead of joining it.

    Returns:
        The profile in NetworkManager's keyfile format.
    """
    lines = ['[connection]', f'id={keyfile_value(name)}', f'uuid={profile_uuid}', 'type=wifi']
    if iface:
        lines.append(f'interface-name={iface}')
    if access_point:
        lines.append('autoconnect=false')
    # As a list of byte values, so that no name needs escaping
    lines += ['', '[wifi]', f'mode={"ap" if access_point else "infrastructure"}',
              'ssid=' + ''.join(f'{b};' for b in ssid)]
    if hidden:
        lines.append('hidden=true')
    if access_point:
        lines += ['band=bg', 'powersave=2']    # 2.4 GHz: every phone has it, in every country
    if key_mgmt != OPEN:
        lines += ['', '[wifi-security]', f'key-mgmt={key_mgmt}']
        if key_mgmt != OWE:
            lines.append(f'psk={keyfile_value(password)}')
        if access_point:
            # WPA2 only. Some phones can't join an access point that offers management frame protection
            lines += ['proto=rsn;', 'pairwise=ccmp;', 'group=ccmp;', 'pmf=1']
    if access_point:
        # Not method=shared, which would route the access point's clients into the robot's other networks
        lines += ['', '[ipv4]', 'method=manual', f'address1={AP_IP}/24', '', '[ipv6]', 'method=disabled']
    else:
        lines += ['', '[ipv4]', 'method=auto', '', '[ipv6]', 'method=auto']
    return '\n'.join(lines) + '\n'


def load_profile(directory: str, name: str, content: str) -> str:
    """
    Save a connection profile and load it into NetworkManager.

    A file rather than `nmcli connection add`, which takes the password as an argument.

    Args:
        directory: PROFILES_DIR or RUNTIME_PROFILES_DIR.
        name: File name.
        content: The profile.

    Returns:
        An error message, or empty if it was loaded.
    """
    path = os.path.join(directory, name)
    try:
        os.makedirs(directory, exist_ok=True)
        if os.path.lexists(path):
            os.unlink(path)
        # NetworkManager ignores profiles that other users can read
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
            f.write(content)
    except OSError as e:
        return f'could not write {path}: {e}'
    res = run('nmcli', 'connection', 'load', path)
    # nmcli exits 0 when NetworkManager rejects the file, and says so on stderr
    return res.stderr.strip() if res.returncode or 'Could not load' in res.stderr else ''


def remove_profile(directory: str, name: str, profile_uuid: str) -> None:
    """
    Disconnect and delete a connection profile. Does nothing if it doesn't exist.

    Args:
        directory: The folder it was saved in.
        name: File name.
        profile_uuid: The profile's UUID.

    Returns:
        None.
    """
    run('nmcli', 'connection', 'down', 'uuid', profile_uuid)
    run('nmcli', 'connection', 'delete', 'uuid', profile_uuid)
    Path(directory, name).unlink(missing_ok=True)    # Left behind if it never loaded


def explain_failure(error: str) -> str:
    """
    Turn nmcli's reason for a failed connection into something to act on.

    Args:
        error: What nmcli printed.

    Returns:
        A sentence for the page.
    """
    if 'Secrets were required' in error or 'supplicant' in error:
        return 'Check the password and try again.'
    if 'could not be found' in error or 'not available' in error or 'No network' in error:
        return 'The network was not found. Move Stretch closer to it, or check its name.'
    if 'IP configuration' in error:
        return 'The network accepted the password but did not give Stretch an IP address.'
    if 'Timeout' in error or 'timed out' in error:
        return 'The network took too long to respond. Check the password and try again.'
    return error.splitlines()[-1] if error else 'Unknown error.'


def connect(iface: str, ssid: bytes, key_mgmt: str, password: str, hidden: bool) -> str:
    """
    Connect to a network, and remember it only if that works.

    Args:
        iface: The Wi-Fi interface. It must not be an access point.
        ssid: The network's name.
        key_mgmt: How the network is secured.
        password: Its password.
        hidden: Whether the network wasn't found by a scan.

    Returns:
        Why it failed, for the page, or empty if the robot is connected.
    """
    if not hidden:
        scan(iface, wanted=ssid)    # NetworkManager only joins networks it has seen recently
    prefix = PROFILE_PREFIX + hashlib.sha256(ssid).hexdigest()[:12] + '.'
    profile_uuid = str(uuid.uuid4())
    name = f'{prefix}{profile_uuid}.nmconnection'
    content = render_profile(profile_uuid, printable_ssid(ssid), ssid, key_mgmt, password, hidden=hidden)
    error = load_profile(PROFILES_DIR, name, content)
    if not error:
        res = run('nmcli', '--wait', '60', 'connection', 'up', 'uuid', profile_uuid, 'ifname', iface, timeout=75)
        error = '' if res.returncode == 0 else (res.stderr.strip() or res.stdout.strip() or 'Unknown error.')
    if error:
        log.warning('Could not connect to %r: %s', printable_ssid(ssid), error)
        remove_profile(PROFILES_DIR, name, profile_uuid)
        return explain_failure(error)
    # Passwords given here earlier for the same network. Profiles made elsewhere are kept
    for old in Path(PROFILES_DIR).glob(f'{prefix}*.nmconnection'):
        if old.name != name:
            remove_profile(PROFILES_DIR, old.name, old.name.split('.')[1])
    return ''


# ==============================================================================
# Firewall, DHCP and DNS of the access point
# ==============================================================================

def iptables(*args: str) -> None:
    """
    Change the IPv4 firewall.

    Args:
        *args: The iptables arguments.

    Returns:
        None.

    Raises:
        SetupError: If iptables fails.
    """
    res = run('iptables', '-w', '10', *args)
    if res.returncode:
        raise SetupError(f'iptables {" ".join(args)}: {res.stderr.strip()}')


def firewall_up(iface: str) -> None:
    """
    Let the access point's clients reach the setup page and nothing else.

    The rules go ahead of ufw's. Those drop DHCP requests, and open SSH, ROS 2 and the Stretch
    Body Server on every interface. IPv6 is off on the access point.

    Args:
        iface: The access point's interface.

    Returns:
        None.

    Raises:
        SetupError: If a rule can't be added.
    """
    firewall_down()
    iptables('-N', CHAIN)
    for protocol, port in (('udp', 67), ('udp', 53), ('tcp', 53), ('tcp', PORTAL_PORT),
                           ('tcp', PORTAL_TLS_PORT)):
        iptables('-A', CHAIN, '-p', protocol, '--dport', str(port), '-j', 'ACCEPT')
    # Refused rather than dropped, so that nothing on a phone waits for a timeout
    iptables('-A', CHAIN, '-p', 'tcp', '-j', 'REJECT', '--reject-with', 'tcp-reset')
    iptables('-A', CHAIN, '-j', 'DROP')
    iptables('-N', f'{CHAIN}-FWD')
    iptables('-A', f'{CHAIN}-FWD', '-j', 'DROP')
    iptables('-t', 'nat', '-N', CHAIN)
    for port, target in (('80', PORTAL_PORT), ('443', PORTAL_TLS_PORT)):
        iptables('-t', 'nat', '-A', CHAIN, '-p', 'tcp', '--dport', port, '-j', 'REDIRECT', '--to-ports', str(target))
    iptables('-I', 'INPUT', '1', '-i', iface, '-j', CHAIN)
    iptables('-I', 'FORWARD', '1', '-i', iface, '-j', f'{CHAIN}-FWD')
    iptables('-t', 'nat', '-I', 'PREROUTING', '1', '-i', iface, '-j', CHAIN)


def firewall_down() -> None:
    """
    Remove the rules of firewall_up(), including ones left by a run that was killed.

    Returns:
        None.
    """
    for table, parent, chain in (('filter', 'INPUT', CHAIN), ('filter', 'FORWARD', f'{CHAIN}-FWD'),
                                 ('nat', 'PREROUTING', CHAIN)):
        prefix = ('iptables', '-w', '10', '-t', table)
        for line in run(*prefix, '-S', parent).stdout.splitlines():
            rule = shlex.split(line)
            if rule[0] == '-A' and chain in rule:
                run(*prefix, '-D', *rule[1:])
        run(*prefix, '-F', chain)
        run(*prefix, '-X', chain)


def start_dnsmasq(iface: str) -> subprocess.Popen:
    """
    Serve DHCP and DNS on the access point. Every name resolves to the robot, which is what
    makes phones and laptops open the setup page.

    Args:
        iface: The access point's interface.

    Returns:
        The running server.

    Raises:
        SetupError: If it doesn't start.
    """
    cmd = ['dnsmasq', '--conf-file=/dev/null', '--keep-in-foreground', '--log-facility=-', '--pid-file', '--no-hosts',
           '--no-resolv', '--bind-interfaces', '--except-interface=lo', f'--interface={iface}',
           f'--listen-address={AP_IP}', f'--address=/#/{AP_IP}', f'--dhcp-range={AP_DHCP_RANGE}',
           '--dhcp-authoritative', '--leasefile-ro']
    try:
        process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)
    except OSError as e:
        raise SetupError(f'dnsmasq: {e}') from e
    try:
        code = process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return process
    raise SetupError(f'dnsmasq exited with status {code}')


# ==============================================================================
# Setup page
# ==============================================================================

@dataclass
class ConnectRequest:
    """
    A network picked on the page.

    Attributes:
        ssid: Its name.
        key_mgmt: How it is secured.
        password: Its password.
        hidden: Whether its name was typed in rather than picked from the scan.
    """

    ssid: bytes
    key_mgmt: str
    password: str
    hidden: bool


class Portal:
    """What the page shows, and what was asked for on it. Shared by the web server's threads and the service."""

    def __init__(self, ap_ssid: str) -> None:
        """
        Initialize an empty portal.

        Args:
            ap_ssid: The access point's name.

        Attributes:
            networks: The networks of the last scan.
            error: Why the last connection attempt failed, or None: {'ssid', 'message'}.
            requests: A ConnectRequest for each network picked, and None for each rescan.
            busy: Whether a request is being handled.
            last_used: When the page was last used (time.monotonic), or None.

        Returns:
            None.
        """
        self.ap_ssid = ap_ssid
        self.networks: list[Network] = []
        self.error: dict[str, str] | None = None
        self.requests: queue.Queue[ConnectRequest | None] = queue.Queue()
        self.busy = False
        self.last_used: float | None = None
        self._lock = threading.Lock()

    def state(self) -> dict:
        """
        Everything the page shows.

        Returns:
            The reply to GET /api/state.
        """
        security = {OPEN: 'open', OWE: 'open', UNSUPPORTED: 'unsupported'}
        return {'ap_ssid': self.ap_ssid, 'hostname': socket.gethostname(), 'busy': self.busy, 'error': self.error,
                'networks': [{'id': n.ssid.hex(), 'ssid': printable_ssid(n.ssid), 'signal': n.signal,
                              'security': security.get(n.key_mgmt, 'password')}
                             for n in self.networks if n.ssid != self.ap_ssid.encode()]}

    def parse_connect(self, body: dict) -> ConnectRequest:
        """
        Check the body of POST /api/connect.

        Args:
            body: {'id', 'password'} for a network of the list, {'ssid', 'password'} for another.

        Returns:
            The request.

        Raises:
            ValueError: With a message for the page, if it isn't valid.
        """
        password = body.get('password') or ''
        name = body.get('ssid') or ''
        if not isinstance(password, str) or not isinstance(name, str):
            raise ValueError('Invalid request.')
        ssid = bytes.fromhex(str(body['id'])) if body.get('id') else name.encode()
        if not 1 <= len(ssid) <= 32:
            raise ValueError('Network names have 1 to 32 characters.')
        known = next((n for n in self.networks if n.ssid == ssid), None)
        key_mgmt = known.key_mgmt if known else (WPA_PSK if password else OPEN)
        if key_mgmt == UNSUPPORTED:
            raise ValueError('This network needs more than a password. Set it up from the desktop of Stretch.')
        problem = password_problem(key_mgmt, password)
        if problem:
            raise ValueError(problem)
        return ConnectRequest(ssid, key_mgmt, password, hidden=known is None)

    def claim(self) -> bool:
        """
        Reserve the service for one request.

        Returns:
            True, or False if another request is being handled.
        """
        with self._lock:
            if self.busy:
                return False
            self.busy = True
            return True


class PortalHandler(BaseHTTPRequestHandler):
    """Serves the setup page, and sends every other address to it."""

    portal: Portal      # Set by start_portal()
    secure: bool        # Whether this is the HTTPS server; set by start_portal()
    timeout = 15        # Seconds to wait for a client that stops sending

    def log_message(self, format: str, *args) -> None:
        """
        Log requests at debug level only: phones check for a captive portal all the time.

        Args:
            format: The message format.
            *args: Its arguments.

        Returns:
            None.
        """
        log.debug(format, *args)

    def _reply(self, status: int, body: bytes = b'', content_type: str = 'application/json', **headers: str) -> None:
        """
        Send a response.

        Args:
            status: HTTP status.
            body: The body.
            content_type: Its type.
            **headers: Other headers.

        Returns:
            None.
        """
        self.send_response(status)
        for name, value in {'Content-Type': content_type, 'Content-Length': str(len(body)),
                            'Cache-Control': 'no-store', **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, status: int, body: dict) -> None:
        """
        Send a JSON response.

        Args:
            status: HTTP status.
            body: The body.

        Returns:
            None.
        """
        self._reply(status, json.dumps(body).encode())

    def _is_ours(self) -> bool:
        """
        Whether the page itself was asked for, rather than a website whose name resolved to the robot.

        Returns:
            True if the request is for the robot's address.
        """
        return self.headers.get('Host', '').split(':')[0] == AP_IP

    def do_GET(self) -> None:
        """
        Serve the page and its state. Anything else is redirected to the page: that is how
        phones and laptops detect a captive portal, and they then open it.

        Returns:
            None.
        """
        path = self.path.split('?')[0]
        if self._is_ours() and path == '/':
            self._reply(200, INDEX_PATH.read_bytes(), 'text/html; charset=utf-8')
        elif self._is_ours() and path == '/api/state':
            self.portal.last_used = time.monotonic()
            self._json(200, self.portal.state())
        else:
            self._reply(302, Location=PORTAL_URL)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        """
        Queue a connection attempt or a rescan, over HTTPS only. The access point stops right after the reply.

        Returns:
            None.
        """
        if not self.secure:
            return self._json(403, {'error': 'Open the setup page over HTTPS.'})
        # Websites can't send JSON here without asking first, which this server doesn't answer
        if not self._is_ours() or self.headers.get_content_type() != 'application/json':
            return self._json(400, {'error': 'Invalid request.'})
        self.portal.last_used = time.monotonic()
        request = None
        if self.path == '/api/connect':
            try:
                length = int(self.headers.get('Content-Length', ''))
                if not 0 < length <= MAX_BODY_BYTES:
                    raise ValueError('Invalid request.')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('Invalid request.')
                request = self.portal.parse_connect(body)
            except json.JSONDecodeError:
                return self._json(400, {'error': 'Invalid request.'})
            except ValueError as e:
                return self._json(400, {'error': str(e)})
        elif self.path != '/api/rescan':
            return self._json(404, {'error': 'Not found.'})
        if not self.portal.claim():
            return self._json(409, {'error': 'Stretch is still working on the last request.'})
        try:
            self._json(202, {})
        finally:
            self.portal.requests.put(request)    # Even if the client is gone, or busy would never end


def create_tls_context() -> ssl.SSLContext:
    """
    Make a self-signed certificate for the setup page.

    It is new each time the service starts, and its key is deleted once loaded, so that robots
    set up from one disk image don't share a key.

    Returns:
        The server's TLS settings.

    Raises:
        SetupError: If openssl fails.
    """
    with tempfile.TemporaryDirectory() as folder:    # Only its owner can open it
        key, certificate = os.path.join(folder, 'key.pem'), os.path.join(folder, 'certificate.pem')
        res = run('openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
                  '-days', '397', '-subj', '/CN=Stretch Wi-Fi setup', '-addext', f'subjectAltName=IP:{AP_IP}',
                  '-addext', 'extendedKeyUsage=serverAuth', '-addext', 'basicConstraints=critical,CA:FALSE',
                  '-keyout', key, '-out', certificate)
        if res.returncode:
            raise SetupError(f'openssl: {res.stderr.strip()}')
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        return context


class PortalServer(ThreadingHTTPServer):
    """A web server that speaks HTTPS if it has a TLS context."""

    tls: ssl.SSLContext | None = None

    def get_request(self) -> tuple:
        """
        Accept a connection. The TLS handshake is left to the connection's own thread, where a
        client that stalls can't hold up the others.

        Returns:
            The connection and the client's address.
        """
        connection, address = super().get_request()
        if self.tls:
            connection = self.tls.wrap_socket(connection, server_side=True, do_handshake_on_connect=False)
        return connection, address

    def handle_error(self, request: object, client_address: object) -> None:
        """
        Log a failed connection. A device that refuses the certificate or leaves is nothing unusual.

        Args:
            request: The connection.
            client_address: The client's address.

        Returns:
            None.
        """
        level = logging.DEBUG if isinstance(sys.exc_info()[1], OSError) else logging.ERROR
        log.log(level, 'Request failed', exc_info=True)


def start_portal(portal: Portal, tls: ssl.SSLContext | None = None) -> PortalServer:
    """
    Start a web server on the access point's address.

    Args:
        portal: What the page shows.
        tls: Serve HTTPS with this certificate, or None for HTTP.

    Returns:
        The running server.

    Raises:
        SetupError: If it can't listen.
    """
    handler = type('Handler', (PortalHandler,), {'portal': portal, 'secure': tls is not None})
    port = PORTAL_TLS_PORT if tls else PORTAL_PORT
    try:
        server = PortalServer((AP_IP, port), handler)
    except OSError as e:
        raise SetupError(f'setup page on {AP_IP}:{port}: {e}') from e
    server.tls = tls
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True).start()
    return server


# ==============================================================================
# Service
# ==============================================================================

class WifiSetup:
    """Starts the access point while the robot has no Wi-Fi, and handles what is asked for on its page."""

    def __init__(self, config: Config) -> None:
        """
        Initialize the service.

        Args:
            config: Its configuration.

        Attributes:
            ap_iface: The interface that is the access point, or None while there is none.
            ap_since: When the access point started (time.monotonic).
            offline_since: When the robot was first seen without Wi-Fi, or None while connected.
            start_after: Don't start the access point before this time.

        Returns:
            None.
        """
        self.config = config
        self.portal = Portal(config.ap_ssid)
        self.ap_iface: str | None = None
        self.ap_since = 0.0
        self.offline_since: float | None = None
        self.start_after = 0.0
        self._dnsmasq: subprocess.Popen | None = None
        self._servers: list[PortalServer] = []
        self._tls: ssl.SSLContext | None = None    # Kept, so that a browser has to accept it only once

    def start_ap(self, iface: str) -> None:
        """
        Scan for networks, then start the access point and the setup page.

        Args:
            iface: The Wi-Fi interface to use.

        Returns:
            None.
        """
        self.portal.networks = scan(iface) or self.portal.networks
        if not any(d.name == iface and d.state == NM_DISCONNECTED for d in wifi_devices()):
            return    # NetworkManager started connecting to a saved network during the scan
        log.info('No Wi-Fi connection: starting access point %r on %s', self.config.ap_ssid, iface)
        self.ap_iface = iface
        try:
            self._tls = self._tls or create_tls_context()
            firewall_up(iface)    # First, so that the access point is never reachable without it
            error = load_profile(RUNTIME_PROFILES_DIR, AP_PROFILE, render_profile(
                AP_UUID, 'Stretch Wi-Fi Setup', self.config.ap_ssid.encode(),
                WPA_PSK if self.config.ap_password else OPEN, self.config.ap_password, iface=iface,
                access_point=True))
            if not error:
                res = run('nmcli', '--wait', '30', 'connection', 'up', 'uuid', AP_UUID, 'ifname', iface, timeout=45)
                error = res.stderr.strip() or 'could not be activated' if res.returncode else ''
            if error:
                raise SetupError(f'access point: {error}')
            self._dnsmasq = start_dnsmasq(iface)
            self._servers.append(start_portal(self.portal))
            self._servers.append(start_portal(self.portal, self._tls))
        except SetupError as e:
            log.error('Could not start the access point: %s', e)
            self.stop_ap()
            self.start_after = time.monotonic() + START_RETRY_SECONDS
            return
        self.ap_since = time.monotonic()
        log.info('Setup page ready at %s', PORTAL_URL)

    def stop_ap(self) -> None:
        """
        Stop the access point and the setup page, or whatever is left of them.

        Returns:
            None.
        """
        for server in self._servers:
            server.shutdown()
            server.server_close()
        self._servers = []
        if self._dnsmasq:
            self._dnsmasq.terminate()
            try:
                self._dnsmasq.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._dnsmasq.kill()
                self._dnsmasq.wait()
        self._dnsmasq = None
        remove_profile(RUNTIME_PROFILES_DIR, AP_PROFILE, AP_UUID)
        firewall_down()    # Last, for the same reason it is first in start_ap()
        self.ap_iface = None

    def tick(self) -> None:
        """
        Compare the Wi-Fi interfaces with what the service is doing, and act on it.

        Returns:
            None.
        """
        now = time.monotonic()
        devices = wifi_devices()
        if self.ap_iface:
            self._check_ap(devices, now)
            return
        if any(d.state == NM_ACTIVATED for d in devices):
            self.offline_since = None
            return
        if self.offline_since is None:
            self.offline_since = now
        if any(NM_PREPARE <= d.state <= NM_DEACTIVATING for d in devices):
            return    # Connecting
        # Turned off or unmanaged interfaces have another state, and are left alone
        usable = [d.name for d in devices if d.state == NM_DISCONNECTED and d.can_ap]
        if usable and now >= self.start_after and now - self.offline_since >= self.config.offline_seconds:
            self.start_ap(usable[0])

    def _check_ap(self, devices: list[Device], now: float) -> None:
        """
        Stop the access point if it was replaced or broke, or to try the saved networks again.

        Args:
            devices: The Wi-Fi interfaces.
            now: The current time.monotonic().

        Returns:
            None.
        """
        running = any(d.name == self.ap_iface and d.state == NM_ACTIVATED and d.connection == AP_UUID
                      for d in devices)
        used = self.portal.last_used
        if not running:
            log.info('The access point was stopped or replaced by another connection')
        elif self._dnsmasq is None or self._dnsmasq.poll() is not None:
            log.error('dnsmasq stopped: restarting the access point')
        elif (now - self.ap_since >= self.config.retry_minutes * 60 and has_saved_networks()
              and (used is None or now - used >= PORTAL_IDLE_SECONDS)):
            log.info('Stopping the access point to look for saved networks')
        else:
            return
        self.stop_ap()
        self.offline_since = time.monotonic()    # Time for NetworkManager to connect by itself

    def handle(self, request: ConnectRequest | None) -> None:
        """
        Do what was asked for on the page. The access point comes back unless that connects the robot.

        Args:
            request: The network to connect to, or None to scan again.

        Returns:
            None.
        """
        iface = self.ap_iface
        try:
            if iface is None:
                return    # The access point stopped since
            time.sleep(REPLY_SECONDS)
            self.stop_ap()
            self.portal.error = None
            self.offline_since = time.monotonic()
            if request:
                name = printable_ssid(request.ssid)
                log.info('Connecting to %r', name)
                error = connect(iface, request.ssid, request.key_mgmt, request.password, request.hidden)
                if not error:
                    log.info('Connected to %r', name)
                    return
                self.portal.error = {'ssid': name, 'message': error}
            self.start_ap(iface)
        finally:
            self.portal.busy = False

    def run(self) -> None:
        """
        Run until the process is told to stop.

        Returns:
            None.
        """
        try:
            self.stop_ap()    # Left over if an earlier run was killed
            while True:
                try:
                    request = self.portal.requests.get(timeout=POLL_SECONDS)
                except queue.Empty:
                    self.tick()
                else:
                    self.handle(request)
        finally:
            self.stop_ap()


def main() -> int:
    """
    Entry point of stretch-wifi-setup.service.

    Returns:
        Process exit status.
    """
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')    # journald adds the time
    if os.geteuid() != 0:
        print('Run this as root, with: sudo systemctl start stretch-wifi-setup', file=sys.stderr)
        return 1
    try:
        config = load_config()
    except ValueError as e:
        log.error('%s', e)
        return EXIT_BAD_CONFIG
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))    # Runs the cleanup in run()
    WifiSetup(config).run()
    return 0


if __name__ == '__main__':
    sys.exit(main())
