"""Tests of the Wi-Fi setup service, with NetworkManager, the firewall and dnsmasq replaced by fakes."""

import http.client
import importlib.util
import json
import re
import shutil
import socket
import ssl
import subprocess
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest

from stretch4_install.paths import factory_os_dir


def load_service() -> ModuleType:
    """
    Import the service, which is installed as a file rather than as part of the package.

    Returns:
        The module.
    """
    path = factory_os_dir() / 'wifi_setup' / 'stretch_wifi_setup.py'
    spec = importlib.util.spec_from_file_location('stretch_wifi_setup', path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch('sys.dont_write_bytecode', True), mock.patch.dict('sys.modules', {spec.name: module}):
        spec.loader.exec_module(module)
    return module


wifi = load_service()
OTHER_UUID = '11111111-1111-1111-1111-111111111111'


def finished(returncode: int = 0, stdout: str = '', stderr: str = '') -> subprocess.CompletedProcess:
    """
    A finished command.

    Args:
        returncode: Its exit status.
        stdout: Its output.
        stderr: Its error output.

    Returns:
        The process.
    """
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


# ==============================================================================
# Configuration and NetworkManager formats
# ==============================================================================

def load_config(tmp_path: Path, settings: str) -> 'wifi.Config':
    """
    Load a configuration on a robot with fleet ID stretch-se4-1234.

    Args:
        tmp_path: Folder for the files.
        settings: Content of wifi_setup.conf.

    Returns:
        The configuration.
    """
    (tmp_path / 'setup').write_text(settings)
    (tmp_path / 'fleet').write_text('HELLO_FLEET_ID=stretch-se4-1234\n')
    with mock.patch.object(wifi, 'CONFIG_PATH', str(tmp_path / 'setup')), \
            mock.patch.object(wifi, 'FLEET_CONFIG_PATH', str(tmp_path / 'fleet')):
        return wifi.load_config()


def test_shipped_config_is_valid(tmp_path: Path) -> None:
    """
    The default wifi_setup.conf loads, names the access point after the robot and leaves it open.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    config = load_config(tmp_path, (factory_os_dir() / 'wifi_setup' / 'wifi_setup.conf').read_text())
    assert config.ap_ssid == 'stretch-se4-1234-setup'
    assert config.ap_password == ''


def test_config_values(tmp_path: Path) -> None:
    """
    Values may be quoted and contain # or =; without a password the access point is open.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    config = load_config(tmp_path, '# comment\nAP_SSID="My robot"\nAP_PASSWORD=pass#word=1\nRETRY_MINUTES=2\n')
    assert (config.ap_ssid, config.ap_password, config.retry_minutes) == ('My robot', 'pass#word=1', 2)
    assert load_config(tmp_path, '').ap_password == ''


@pytest.mark.parametrize('settings', ['AP_PASSWORD=short\n', f'AP_PASSWORD=\nAP_SSID={"x" * 33}\n',
                                      'AP_PASSWORD=\nOFFLINE_SECONDS=soon\n'])
def test_bad_config_is_rejected(tmp_path: Path, settings: str) -> None:
    """
    An invalid configuration stops the service; in particular, a bad password doesn't give an open access point.

    Args:
        tmp_path: Pytest's temporary directory.
        settings: Content of wifi_setup.conf.

    Returns:
        None.
    """
    with pytest.raises(ValueError):
        load_config(tmp_path, settings)


def test_wifi_devices() -> None:
    """
    Only Wi-Fi interfaces are listed, with their state number and active connection.

    Returns:
        None.
    """
    output = (f'GENERAL.DEVICE:wlo1\nGENERAL.TYPE:wifi\nGENERAL.STATE:100 (connected)\nGENERAL.CON-UUID:{OTHER_UUID}\n'
              'WIFI-PROPERTIES.AP:yes\n\nGENERAL.DEVICE:eth0\nGENERAL.TYPE:ethernet\nGENERAL.STATE:100 (connected)\n\n'
              'GENERAL.DEVICE:p2p-dev-wlo1\nGENERAL.TYPE:wifi-p2p\nGENERAL.STATE:30 (disconnected)\n')
    with mock.patch.object(wifi, 'run', return_value=finished(stdout=output)):
        assert wifi.wifi_devices() == [wifi.Device('wlo1', 100, OTHER_UUID, True)]


@pytest.mark.parametrize('security, expected', [
    ('', wifi.OPEN), ('--', wifi.OPEN), ('OWE', wifi.OWE), ('WPA1 WPA2', wifi.WPA_PSK), ('WPA2 WPA3', wifi.WPA_PSK),
    ('WPA3', wifi.SAE), ('WPA2 802.1X', wifi.UNSUPPORTED), ('WEP', wifi.UNSUPPORTED),
])
def test_parse_security(security: str, expected: str) -> None:
    """
    nmcli's SECURITY column maps to a key-mgmt.

    Args:
        security: The column.
        expected: The key-mgmt.

    Returns:
        None.
    """
    assert wifi.parse_security(security) == expected


def test_parse_scan() -> None:
    """
    Access points of one network are merged, hidden networks and garbage are dropped, strongest first.

    Returns:
        None.
    """
    lab, office = b'Lab'.hex(), 'Café: 5G'.encode().hex()
    networks = wifi.parse_scan(f'{lab}:40:WPA2\n{office}:60:WPA3\n{lab}:80:WPA2\n:90:WPA2\n0000:90:WPA2\nnot hex\n')
    assert [(n.ssid.decode(), n.signal, n.key_mgmt) for n in networks] == [('Lab', 80, wifi.WPA_PSK),
                                                                          ('Café: 5G', 60, wifi.SAE)]


@pytest.mark.skipif(shutil.which('nmcli') is None, reason='needs nmcli')
@pytest.mark.parametrize('ssid, password, nm_ssid', [
    (b'Lab 5G', 'plain password', 'Lab 5G'),
    (b'1;2;', ' \\s leading; #"quoted" = trailing ', '1\\\\;2\\\\;'),
    (b'evil\n[connection]\nid=x', 'a\\\\b\\n;12345', None),
])
@pytest.mark.parametrize('access_point', [False, True])
def test_profile_round_trip(ssid: bytes, password: str, nm_ssid: str | None, access_point: bool) -> None:
    """
    NetworkManager reads back the exact name and password, and a name can't add settings to the profile.

    Args:
        ssid: The network's name.
        password: Its password.
        nm_ssid: The name as NetworkManager writes it, or None for a list of its bytes.
        access_point: Whether the profile is the access point's.

    Returns:
        None.
    """
    profile = wifi.render_profile(OTHER_UUID, wifi.printable_ssid(ssid), ssid, wifi.WPA_PSK, password,
                                  access_point=access_point)
    res = subprocess.run(['nmcli', '--offline', 'connection', 'modify', 'connection.autoconnect-priority', '0'],
                         input=profile, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines.count('[connection]') == 1 and f'uuid={OTHER_UUID}' in lines
    assert 'ssid=' + (nm_ssid or ''.join(f'{b};' for b in ssid)) in lines
    assert f'mode={"ap" if access_point else "infrastructure"}' in lines
    # NetworkManager escapes backslashes and only the spaces that need it
    psk = next(line for line in lines if line.startswith('psk=')).removeprefix('psk=')
    assert re.sub(r'\\(.)', lambda m: {'s': ' '}.get(m[1], m[1]), psk) == password


@pytest.mark.parametrize('key_mgmt, password, ok', [
    (wifi.WPA_PSK, '12345678', True), (wifi.WPA_PSK, '1234567', False), (wifi.WPA_PSK, 'x' * 63, True),
    (wifi.WPA_PSK, 'x' * 64, False), (wifi.WPA_PSK, 'a1' * 32, True), (wifi.WPA_PSK, 'line\nbreak', False),
    (wifi.SAE, 'abc', True), (wifi.SAE, '', False), (wifi.SAE, 'line\nbreak', False), (wifi.OPEN, '', True),
])
def test_password_problem(key_mgmt: str, password: str, ok: bool) -> None:
    """
    Passwords that can't be right, or could add lines to a profile, are refused.

    Args:
        key_mgmt: How the network is secured.
        password: The password.
        ok: Whether it is accepted.

    Returns:
        None.
    """
    assert (wifi.password_problem(key_mgmt, password) == '') == ok


# ==============================================================================
# Connecting
# ==============================================================================

def try_connect(directory: Path, password: str, up: subprocess.CompletedProcess) -> tuple[str, list[tuple]]:
    """
    Connect to the network Lab, with a fake nmcli.

    Args:
        directory: Folder for the profiles.
        password: The password.
        up: The result of `nmcli connection up`.

    Returns:
        What connect() returned, and the commands it ran.
    """
    commands = []

    def run(*cmd: str, timeout: float = 30) -> subprocess.CompletedProcess:
        commands.append(cmd)
        if 'up' in cmd:
            return up
        return finished(stdout=f'{b"Lab".hex()}:80:WPA2\n' if 'list' in cmd else '')

    with mock.patch.object(wifi, 'run', side_effect=run), mock.patch.object(wifi, 'PROFILES_DIR', str(directory)):
        return wifi.connect('wlo1', b'Lab', wifi.WPA_PSK, password, hidden=False), commands


def test_connect_saves_one_private_profile(tmp_path: Path) -> None:
    """
    A network that connects is remembered in a file only root can read, replacing the one from an earlier
    setup. The password is never a command's argument, where any user could read it.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    (tmp_path / 'Made in settings.nmconnection').write_text('')
    for password in ('old password', 'new password'):
        error, commands = try_connect(tmp_path, password, finished())
        assert error == ''
        assert not any(password in arg for cmd in commands for arg in cmd)
    saved = list(tmp_path.glob(f'{wifi.PROFILE_PREFIX}*'))
    assert len(saved) == 1 and 'psk=new\\spassword' in saved[0].read_text()
    assert saved[0].stat().st_mode & 0o777 == 0o600
    assert (tmp_path / 'Made in settings.nmconnection').exists()


def test_failed_connect_keeps_what_worked(tmp_path: Path) -> None:
    """
    A wrong password is explained and not saved, and the profile that worked before is kept.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        None.
    """
    try_connect(tmp_path, 'old password', finished())
    before = list(tmp_path.iterdir())
    error, _ = try_connect(tmp_path, 'wrong password', finished(
        4, stderr='Error: Connection activation failed: Secrets were required, but not provided'))
    assert 'password' in error
    assert list(tmp_path.iterdir()) == before


# ==============================================================================
# When the access point runs
# ==============================================================================

class Robot:
    """The service with a fake clock and a fake radio."""

    def __init__(self) -> None:
        """
        Initialize a robot whose only Wi-Fi interface is disconnected.

        Returns:
            None.
        """
        self.now = 1000.0
        self.devices = [wifi.Device('wlo1', wifi.NM_DISCONNECTED, '', True)]
        self.service = wifi.WifiSetup(wifi.Config('robot-setup', 'hellorobot', offline_seconds=30, retry_minutes=5))
        self.service.start_ap = mock.Mock(side_effect=self._start)
        self.service.stop_ap = mock.Mock(side_effect=self._stop)

    def _start(self, iface: str) -> None:
        self.service.ap_iface, self.service.ap_since = iface, self.now
        self.service._dnsmasq = mock.Mock(poll=mock.Mock(return_value=None))
        self.devices = [wifi.Device(iface, wifi.NM_ACTIVATED, wifi.AP_UUID, True)]

    def _stop(self) -> None:
        if self.service.ap_iface:
            self.service.ap_iface = None
            self.devices = [wifi.Device('wlo1', wifi.NM_DISCONNECTED, '', True)]

    def tick(self, seconds: float = 0, saved: bool = True) -> bool:
        """
        Let time pass, then run the service's check.

        Args:
            seconds: How much time passes.
            saved: Whether NetworkManager has a saved network.

        Returns:
            Whether the access point is running afterwards.
        """
        self.now += seconds
        with mock.patch.object(wifi, 'wifi_devices', return_value=self.devices), \
                mock.patch.object(wifi, 'has_saved_networks', return_value=saved), \
                mock.patch.object(wifi.time, 'monotonic', side_effect=lambda: self.now):
            self.service.tick()
        return self.service.ap_iface is not None


@pytest.fixture
def robot() -> Robot:
    """
    A robot without Wi-Fi.

    Returns:
        The robot.
    """
    return Robot()


def test_access_point_starts_after_the_delay(robot: Robot) -> None:
    """
    The access point starts only once the robot was without Wi-Fi for the whole delay.

    Args:
        robot: The robot fixture.

    Returns:
        None.
    """
    assert not robot.tick()
    assert not robot.tick(29)
    robot.devices[0].state = wifi.NM_ACTIVATED
    assert not robot.tick(5)
    robot.devices[0].state = wifi.NM_DISCONNECTED
    assert not robot.tick(1)        # Counts from here again
    assert robot.tick(30)


@pytest.mark.parametrize('state', [20, 10, 70, wifi.NM_ACTIVATED])
def test_access_point_leaves_the_radio_alone(robot: Robot, state: int) -> None:
    """
    No access point while Wi-Fi is turned off, unmanaged, connecting or connected.

    Args:
        robot: The robot fixture.
        state: NetworkManager's device state.

    Returns:
        None.
    """
    robot.devices[0].state = state
    robot.tick()
    assert not robot.tick(3600)


def test_second_wifi_interface_counts(robot: Robot) -> None:
    """
    A robot connected through another Wi-Fi interface, e.g. a USB one, is connected.

    Args:
        robot: The robot fixture.

    Returns:
        None.
    """
    robot.devices.append(wifi.Device('wlx0', wifi.NM_ACTIVATED, OTHER_UUID, True))
    robot.tick()
    assert not robot.tick(3600)


def test_saved_networks_are_retried(robot: Robot) -> None:
    """
    An unused access point pauses every few minutes, so that the robot reconnects once its network is back.

    Args:
        robot: The robot fixture.

    Returns:
        None.
    """
    robot.tick()
    assert robot.tick(30)
    assert robot.tick(299)
    assert not robot.tick(1)
    assert not robot.tick(29)       # NetworkManager's time to connect
    assert robot.tick(1)


def test_access_point_stays_while_useful(robot: Robot) -> None:
    """
    The access point doesn't pause while its page is in use, or with no saved network to look for.

    Args:
        robot: The robot fixture.

    Returns:
        None.
    """
    robot.tick()
    assert robot.tick(30)
    assert robot.tick(3600, saved=False)
    robot.service.portal.last_used = robot.now
    assert robot.tick(wifi.PORTAL_IDLE_SECONDS - 1)
    assert not robot.tick(1)


def test_replaced_access_point_is_cleaned_up(robot: Robot) -> None:
    """
    When the robot is connected from its own desktop, the access point's leftovers are removed.

    Args:
        robot: The robot fixture.

    Returns:
        None.
    """
    robot.tick()
    assert robot.tick(30)
    robot.devices = [wifi.Device('wlo1', wifi.NM_ACTIVATED, OTHER_UUID, True)]
    assert not robot.tick(5)
    robot.service.stop_ap.assert_called_once()


@pytest.mark.parametrize('error', ['', 'Check the password and try again.'])
def test_access_point_returns_only_after_a_failure(robot: Robot, error: str) -> None:
    """
    Picking a network stops the access point. It comes back, with the reason, if connecting failed.

    Args:
        robot: The robot fixture.
        error: What connect() returns.

    Returns:
        None.
    """
    robot._start('wlo1')
    portal = robot.service.portal
    assert portal.claim() and not portal.claim()
    with mock.patch.object(wifi, 'connect', return_value=error) as connect, mock.patch.object(wifi.time, 'sleep'):
        robot.service.handle(wifi.ConnectRequest(b'Lab', wifi.WPA_PSK, 'password', False))
    connect.assert_called_once_with('wlo1', b'Lab', wifi.WPA_PSK, 'password', False)
    assert (robot.service.ap_iface is not None) == bool(error)
    assert portal.error == ({'ssid': 'Lab', 'message': error} if error else None)
    assert not portal.busy


def test_failed_start_is_undone() -> None:
    """
    If the firewall rules can't be added, no access point is broadcast, and starting is not retried right away.

    Returns:
        None.
    """
    service = wifi.WifiSetup(wifi.Config('robot-setup', 'hellorobot'))
    commands = []

    def run(*cmd: str, timeout: float = 30) -> subprocess.CompletedProcess:
        commands.append(cmd)
        return finished(1 if cmd[0] == 'iptables' else 0)

    with mock.patch.object(wifi, 'run', side_effect=run), mock.patch.object(wifi, 'scan', return_value=[]), \
            mock.patch.object(wifi, 'create_tls_context'), \
            mock.patch.object(wifi, 'wifi_devices', return_value=[wifi.Device('wlo1', wifi.NM_DISCONNECTED)]), \
            mock.patch.object(wifi.Path, 'unlink'):
        service.start_ap('wlo1')
    assert service.ap_iface is None and service.start_after > wifi.time.monotonic()
    assert not any('up' in cmd for cmd in commands)


# ==============================================================================
# Setup page
# ==============================================================================

@pytest.fixture(scope='module')
def tls() -> ssl.SSLContext:
    """
    A certificate made by the service.

    Returns:
        The server's TLS settings.
    """
    if shutil.which('openssl') is None:
        pytest.skip('needs openssl')
    with mock.patch.object(wifi, 'AP_IP', '127.0.0.1'):
        return wifi.create_tls_context()


@pytest.fixture
def page(tls: ssl.SSLContext):
    """
    The setup page served on loopback over HTTP and HTTPS, with three networks nearby.

    Args:
        tls: The certificate fixture.

    Yields:
        The portal, and a function (method, path, body, secure, headers) that returns (status, headers,
        body). Its ports attribute has the HTTP and HTTPS ports.
    """
    portal = wifi.Portal('robot-setup')
    portal.networks = [wifi.Network(b'Lab', 80, wifi.WPA_PSK), wifi.Network(b'eduroam', 70, wifi.UNSUPPORTED),
                       wifi.Network(b'Guest', 60, wifi.OPEN), wifi.Network(b'robot-setup', 50, wifi.WPA_PSK)]
    with mock.patch.object(wifi, 'AP_IP', '127.0.0.1'), mock.patch.object(wifi, 'PORTAL_PORT', 0), \
            mock.patch.object(wifi, 'PORTAL_TLS_PORT', 0):
        servers = [wifi.start_portal(portal), wifi.start_portal(portal, tls)]
        plain_port, tls_port = (s.server_address[1] for s in servers)

        def request(method: str, path: str, body: object = None, secure: bool = True, **headers: str) -> tuple:
            if secure:
                context = ssl._create_unverified_context()    # As if the browser's warning was accepted
                connection = http.client.HTTPSConnection('127.0.0.1', tls_port, timeout=5, context=context)
            else:
                connection = http.client.HTTPConnection('127.0.0.1', plain_port, timeout=5)
            if body is not None:
                headers.setdefault('Content-Type', 'application/json')
            connection.request(method, path, None if body is None else json.dumps(body), headers)
            reply = connection.getresponse()
            return reply.status, reply.headers, reply.read()

        request.ports = plain_port, tls_port
        yield portal, request
        for server in servers:
            server.shutdown()
            server.server_close()


def test_every_other_address_leads_to_the_page(page) -> None:
    """
    Connectivity checks are redirected to the page, which makes devices open it. They don't count as using it.

    Args:
        page: The page fixture.

    Returns:
        None.
    """
    portal, request = page
    for path, host in (('/hotspot-detect.html', 'captive.apple.com'), ('/generate_204', '127.0.0.1'),
                       ('/', 'example.com'), ('/api/state', 'example.com')):
        status, headers, _ = request('GET', path, secure=False, Host=host)
        assert (status, headers['Location']) == (302, wifi.PORTAL_URL)
    for secure in (False, True):
        status, _, body = request('GET', '/', secure=secure)
        assert status == 200 and b'Connect Stretch to Wi-Fi' in body
    assert portal.last_used is None


def test_password_needs_https(page) -> None:
    """
    Nothing can be asked for over HTTP, so a password is never accepted unencrypted.

    Args:
        page: The page fixture.

    Returns:
        None.
    """
    portal, request = page
    assert request('POST', '/api/connect', {'ssid': 'Guest'}, secure=False)[0] == 403
    assert request('POST', '/api/rescan', {}, secure=False)[0] == 403
    assert portal.requests.empty() and not portal.busy


def test_stalled_client_does_not_block_others(page) -> None:
    """
    A device that connects to the HTTPS port but never finishes the handshake doesn't hold up the page.

    Args:
        page: The page fixture.

    Returns:
        None.
    """
    _, request = page
    with socket.create_connection(('127.0.0.1', request.ports[1])):
        assert request('GET', '/api/state')[0] == 200


def test_certificate(tls: ssl.SSLContext, page) -> None:
    """
    Each certificate has its own key, and is for the robot's address, which browsers require before
    they offer to continue.

    Args:
        tls: The certificate fixture.
        page: The page fixture.

    Returns:
        None.
    """
    pem = ssl.get_server_certificate(('127.0.0.1', page[1].ports[1]))
    # Trusted explicitly, it verifies, host name included
    context = ssl.create_default_context(cadata=pem)
    with socket.create_connection(('127.0.0.1', page[1].ports[1]), timeout=5) as connection, \
            context.wrap_socket(connection, server_hostname='127.0.0.1') as secure:
        assert secure.version() in ('TLSv1.2', 'TLSv1.3')
    other = wifi.PortalServer(('127.0.0.1', 0), wifi.PortalHandler)
    other.tls = wifi.create_tls_context()
    wifi.threading.Thread(target=other.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True).start()
    assert ssl.get_server_certificate(other.server_address) != pem
    other.shutdown()
    other.server_close()


def test_page_loads_nothing_from_the_internet() -> None:
    """
    The page is one file: the device showing it has no internet access.

    Returns:
        None.
    """
    html = wifi.INDEX_PATH.read_text().replace('http://www.w3.org/2000/svg', '')
    html = html.replace('https://10.41.0.1', '')    # The robot itself
    assert '//' not in html.replace('// ', '') and ' src=' not in html and '<link' not in html


def test_state(page) -> None:
    """
    The page gets the nearby networks, without the robot's own, and counts as in use.

    Args:
        page: The page fixture.

    Returns:
        None.
    """
    portal, request = page
    state = json.loads(request('GET', '/api/state')[2])
    assert [(n['ssid'], n['security']) for n in state['networks']] == [
        ('Lab', 'password'), ('eduroam', 'unsupported'), ('Guest', 'open')]
    assert portal.last_used is not None


@pytest.mark.parametrize('body, expected', [
    ({'id': b'Lab'.hex(), 'password': 'password'}, wifi.ConnectRequest(b'Lab', wifi.WPA_PSK, 'password', False)),
    ({'id': b'Guest'.hex()}, wifi.ConnectRequest(b'Guest', wifi.OPEN, '', False)),
    ({'ssid': 'Hidden', 'password': 'password'}, wifi.ConnectRequest(b'Hidden', wifi.WPA_PSK, 'password', True)),
    ({'ssid': 'Hidden', 'password': ''}, wifi.ConnectRequest(b'Hidden', wifi.OPEN, '', True)),
    ({'ssid': 'Lab', 'password': 'password'}, wifi.ConnectRequest(b'Lab', wifi.WPA_PSK, 'password', False)),
])
def test_connect_request(page, body: dict, expected: 'wifi.ConnectRequest') -> None:
    """
    A picked or typed network is queued once; a second request is refused until it is done.

    Args:
        page: The page fixture.
        body: The request.
        expected: What is queued.

    Returns:
        None.
    """
    portal, request = page
    assert request('POST', '/api/connect', body)[0] == 202
    assert portal.requests.get(timeout=5) == expected
    assert request('POST', '/api/rescan', {})[0] == 409


@pytest.mark.parametrize('body', [
    {'id': b'Lab'.hex(), 'password': 'short'}, {'id': b'eduroam'.hex(), 'password': 'password'},
    {'id': 'zz', 'password': 'password'}, {'ssid': ''}, {'ssid': 'x' * 33}, {'ssid': 'Lab', 'password': 12345678},
    {'ssid': ['Lab']}, [], {'ssid': 'Lab', 'password': 'x' * 5000},
])
def test_bad_connect_requests(page, body: object) -> None:
    """
    Invalid requests are refused with a message, and the access point stays up.

    Args:
        page: The page fixture.
        body: The request.

    Returns:
        None.
    """
    portal, request = page
    status, _, reply = request('POST', '/api/connect', body)
    assert status == 400 and json.loads(reply)['error']
    assert portal.requests.empty() and not portal.busy


def test_other_websites_cannot_post(page) -> None:
    """
    Requests a website could make a browser send, a form or one to another host name, are refused.

    Args:
        page: The page fixture.

    Returns:
        None.
    """
    portal, request = page
    body = {'ssid': 'Guest'}
    assert request('POST', '/api/connect', body, **{'Content-Type': 'text/plain'})[0] == 400
    assert request('POST', '/api/connect', body, Host='example.com')[0] == 400
    assert portal.requests.empty()
