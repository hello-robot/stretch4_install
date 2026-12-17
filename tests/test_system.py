"""Tests of stretch_install_system and its firewall rule matching, with the computer's state replaced by fakes."""

import json
import socket
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import pytest

from stretch4_install import ufw_rules
from stretch4_install.paths import factory_os_dir
from stretch4_install.updaters import system
from stretch4_install.updaters.base import (
    STATUS_ERROR,
    STATUS_INFO,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_UPDATE,
    UpdateItem,
)
from stretch4_install.updaters.system import SystemUpdater

# As `ufw show added` prints the rules of stretch_configure_firewall.sh
ADDED = """Added user rules (see 'ufw status' for running firewall):
ufw allow 22/tcp comment 'Stretch: SSH'
ufw allow in on eth0 from 192.168.1.201 to any port 2368 proto udp comment 'Stretch: right lidar'
ufw allow in on eth0 from 192.168.1.202 to any port 2378 proto udp comment 'Stretch: left lidar'
ufw allow in on eth0 from 192.168.1.201 to any port 319:320 proto udp comment 'Stretch: right lidar PTP'
ufw allow in on eth0 from 192.168.1.202 to any port 319:320 proto udp comment 'Stretch: left lidar PTP'
ufw allow in on eth0 from 192.168.1.101 comment 'Stretch: Jetson'
ufw allow 7447/tcp comment 'Stretch: ROS 2 Zenoh router'
ufw allow 23114:23116/tcp comment 'Stretch: Body Server ZMQ'
ufw allow 80/tcp comment 'Stretch: web teleop HTTP'
ufw allow 443/tcp comment 'Stretch: web teleop HTTPS'
ufw allow 3389:3390/tcp comment 'Stretch: RDP'
ufw allow 21118/tcp comment 'Stretch: RustDesk direct IP'
"""
NO_LIDARS = '\n'.join(line for line in ADDED.splitlines() if 'lidar' not in line)


@pytest.fixture
def updater() -> SystemUpdater:
    """
    A system updater whose internal network is on eth0.

    Returns:
        The updater.
    """
    updater = SystemUpdater()
    updater.interface = 'eth0'
    return updater


@pytest.fixture
def firewall(updater: SystemUpdater, tmp_path: Path) -> Callable[..., list[UpdateItem]]:
    """
    Runs the firewall check against fake ufw rules.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.

    Returns:
        A function of the rules (None if they can't be read), ENABLED and the default policy.
    """
    def check(added: str | None, enabled: str = 'yes', policy: str = 'DROP') -> list[UpdateItem]:
        (tmp_path / 'ufw.conf').write_text(f'# comment\nENABLED={enabled}\n')
        (tmp_path / 'defaults').write_text(f'DEFAULT_INPUT_POLICY="{policy}"\n')
        with mock.patch.object(system, 'UFW_CONF', str(tmp_path / 'ufw.conf')), \
                mock.patch.object(system, 'UFW_DEFAULTS', str(tmp_path / 'defaults')), \
                mock.patch.object(system, 'ufw_added_rules', return_value=added), \
                mock.patch.object(ufw_rules, 'load_app_profiles', return_value={'OpenSSH': ['22/tcp']}):
            return updater._check_firewall()
    return check


@pytest.mark.parametrize('added', [
    ADDED,
    ADDED.replace('allow 22/tcp', 'allow OpenSSH'),
    ADDED.replace('allow 22/tcp', 'limit 20:30/tcp'),
    NO_LIDARS + '\nufw allow from 192.168.1.0/24',
    NO_LIDARS + '\nufw allow in on eth0',
    ADDED + 'ufw deny from 192.168.1.201',      # The allow rules come first, so they win
])
def test_firewall_allows(firewall: Callable[..., list[UpdateItem]], added: str) -> None:
    """
    The whitelist's own rules pass, and so do broader ones.

    Args:
        firewall: The firewall fixture.
        added: The firewall's rules.

    Returns:
        None.
    """
    assert [(i.key, i.status, i.detail) for i in firewall(added)] == [('firewall', STATUS_OK, '')]


@pytest.mark.parametrize('added', [
    NO_LIDARS,
    ADDED.replace('2368', '9999').replace('2378', '9999'),
    ADDED.replace('proto udp', 'proto tcp'),
    ADDED.replace('eth0', 'eth1'),
    ADDED.replace('from 192.168.1.20', 'from 192.168.1.5'),
    NO_LIDARS + '\nufw allow out on eth0 from 192.168.1.0/24\nufw route allow in on eth0',
])
def test_firewall_blocks_lidars(firewall: Callable[..., list[UpdateItem]], added: str) -> None:
    """
    Missing lidar rules, or ones for other traffic, are offered for install.

    Args:
        firewall: The firewall fixture.
        added: The firewall's rules.

    Returns:
        None.
    """
    item, = firewall(added)
    assert item.status == STATUS_UPDATE and item.action
    assert 'right lidar (port 2368/udp from 192.168.1.201 on eth0)' in item.detail
    assert 'left lidar' in item.detail and 'SSH' not in item.detail


def test_firewall_deny_rule(firewall: Callable[..., list[UpdateItem]]) -> None:
    """
    An earlier deny rule is an error: installing the whitelist again would not fix it.

    Args:
        firewall: The firewall fixture.

    Returns:
        None.
    """
    item, = firewall('ufw deny from 192.168.1.201\n' + ADDED)
    assert item.status == STATUS_ERROR and not item.action
    assert 'right lidar' in item.detail and 'left lidar' not in item.detail


def test_firewall_off(updater: SystemUpdater, firewall: Callable[..., list[UpdateItem]]) -> None:
    """
    A firewall that is off is offered for install, along with permission to check it afterwards.

    Args:
        updater: The updater fixture.
        firewall: The firewall fixture.

    Returns:
        None.
    """
    item, = firewall(None, enabled='no')
    assert item.status == STATUS_MISSING and item.is_pending and item.action
    with mock.patch.object(system, 'run_command', return_value=True) as run_command:
        assert updater.apply([item], print)
    commands = [c.args[0] for c in run_command.call_args_list]
    assert [c[:2] for c in commands[:2]] == [['sudo', 'visudo'], ['sudo', 'install']]
    assert commands[2] == ['bash', str(updater.firewall_script), '-i', 'eth0']


def test_firewall_default_allow(firewall: Callable[..., list[UpdateItem]]) -> None:
    """
    A firewall that lets everything in by default blocks nothing.

    Args:
        firewall: The firewall fixture.

    Returns:
        None.
    """
    assert firewall('(None)', policy='ACCEPT')[0].status == STATUS_OK


def test_firewall_unreadable(firewall: Callable[..., list[UpdateItem]]) -> None:
    """
    Without permission to list the rules, the sudoers file is offered and the firewall isn't judged.

    Args:
        firewall: The firewall fixture.

    Returns:
        None.
    """
    assert [(i.key, i.status) for i in firewall(None)] == [('firewall_access', STATUS_MISSING),
                                                           ('firewall', STATUS_INFO)]


def test_firewall_without_internal_interface(updater: SystemUpdater,
                                             firewall: Callable[..., list[UpdateItem]]) -> None:
    """
    Rules tied to the internal interface aren't reported as missing when it can't be found.

    Args:
        updater: The updater fixture.
        firewall: The firewall fixture.

    Returns:
        None.
    """
    updater.interface = None
    assert firewall(ADDED)[0].status == STATUS_OK


@pytest.mark.parametrize('script', ['', 'sudo ufw allow "$UNKNOWN/tcp" > /dev/null'])
def test_unreadable_whitelist(script: str) -> None:
    """
    A whitelist that can't be fully parsed raises, rather than passing a firewall that blocks the rest.

    Args:
        script: The firewall script's text.

    Returns:
        None.
    """
    with pytest.raises(ValueError):
        ufw_rules.parse_whitelist(script, 'eth0')


@pytest.mark.parametrize('key, values, status', [
    (system.KEY_UDP_BUFFER, {'net/core/rmem_max': '262144000'}, STATUS_OK),
    (system.KEY_UDP_BUFFER, {'net/core/rmem_max': '999999999'}, STATUS_OK),
    (system.KEY_UDP_BUFFER, {'net/core/rmem_max': '4194304'}, STATUS_UPDATE),
    (system.KEY_UDP_BUFFER, {}, STATUS_UPDATE),
    (system.KEY_ARP, {'net/ipv4/conf/all/arp_ignore': '1', 'net/ipv4/conf/all/arp_announce': '2'}, STATUS_OK),
    (system.KEY_ARP, {'net/ipv4/conf/all/arp_ignore': '1', 'net/ipv4/conf/all/arp_announce': '0'}, STATUS_UPDATE),
])
def test_sysctl(updater: SystemUpdater, tmp_path: Path, key: str, values: dict[str, str], status: str) -> None:
    """
    Kernel settings are compared with the installer's sysctl files.

    Args:
        updater: The updater fixture.
        tmp_path: Pytest's temporary directory.
        key: The item's key.
        values: The running kernel's settings.
        status: The expected status.

    Returns:
        None.
    """
    for name, value in values.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(value + '\n')
    with mock.patch.object(system, 'PROC_SYS', str(tmp_path)):
        assert updater._check_sysctl(key, 'name').status == status


@pytest.mark.parametrize('saved, works', [('', True), ('', False), ('{ ip = 192.168.1.101/32 }', True)])
def test_routes(updater: SystemUpdater, saved: str, works: bool) -> None:
    """
    A device reached through Wi-Fi is reported; its route is saved once, applied, and then verified.

    Args:
        updater: The updater fixture.
        saved: The routes already in the connection's profile.
        works: Whether restarting the connection brings the route up.

    Returns:
        None.
    """
    commands = []

    def run(*cmd: str) -> str:
        if cmd[0] == 'nmcli':
            return saved if 'ipv4.routes' in cmd else 'internal\n'
        fixed = works and any('up' in c for c in commands)
        return json.dumps([{'dev': 'wlan0' if cmd[-1] == '192.168.1.101' and not fixed else 'eth0'}])

    def run_command(cmd: list[str], *_args, **_kwargs) -> bool:
        commands.append(cmd)
        return True

    with mock.patch.object(system, '_run', side_effect=run), \
            mock.patch.object(system, 'run_command', side_effect=run_command):
        item = updater._check_routes()
        assert item.status == STATUS_UPDATE
        assert 'Jetson' in item.detail and 'lidar' not in item.detail
        assert updater.apply([item], print) is works
    modify = [['sudo', 'nmcli', 'connection', 'modify', 'internal', '+ipv4.routes', '192.168.1.101/32']]
    assert commands == ([] if saved else modify) + [['sudo', 'nmcli', 'connection', 'up', 'internal']]


def test_no_internal_interface(updater: SystemUpdater) -> None:
    """
    Without the internal network, the routes item is an error and the lidars aren't checked.

    Args:
        updater: The updater fixture.

    Returns:
        None.
    """
    updater.interface = None
    assert updater._check_routes().status == STATUS_ERROR
    assert updater._check_lidars() == []


def test_invalid_sudoers_is_not_installed(updater: SystemUpdater) -> None:
    """
    The sudoers file is only installed when visudo accepts it.

    Args:
        updater: The updater fixture.

    Returns:
        None.
    """
    item = UpdateItem(key=system.KEY_FIREWALL_ACCESS, name='', status=STATUS_MISSING)
    with mock.patch.object(system, 'run_command', return_value=False) as run_command:
        assert not updater.apply([item], print)
    assert [c.args[0][:2] for c in run_command.call_args_list] == [['sudo', 'visudo']]


def test_sudoers_allows_the_command_the_check_runs() -> None:
    """
    The sudoers file grants exactly the command that lists the rules.

    Returns:
        None.
    """
    assert '/usr/sbin/ufw show added\n' in (factory_os_dir() / system.SUDOERS_FILE).read_text()


def test_lidar_streams() -> None:
    """
    A lidar streams when packets arrive from its address; a port in use is left alone.

    Returns:
        None.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as busy, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        busy.bind(('0.0.0.0', 0))
        port = busy.getsockname()[1]
        assert system.lidar_streams('127.0.0.1', port, 0.1) is None
        busy.close()
        assert system.lidar_streams('127.0.0.1', port, 0.1) is False
        real_select = system.select.select

        def send_then_select(*args):
            sender.sendto(b'points', ('127.0.0.1', port))
            return real_select(*args)

        with mock.patch.object(system.select, 'select', side_effect=send_then_select):
            assert system.lidar_streams('127.0.0.1', port, 0.5) is True
            assert system.lidar_streams('192.168.1.201', port, 0.1) is False


@pytest.mark.parametrize('streaming, ping, status, text', [
    (True, None, STATUS_OK, ''),
    (None, None, STATUS_INFO, 'in use'),
    (False, 'reply', STATUS_ERROR, 'check the firewall'),
    (False, None, STATUS_ERROR, 'power'),
])
def test_lidars(updater: SystemUpdater, streaming: bool | None, ping: str | None, status: str, text: str) -> None:
    """
    A silent lidar is an error, which says whether the firewall or the lidar itself is suspect.

    Args:
        updater: The updater fixture.
        streaming: What lidar_streams() returns.
        ping: ping's output, or None if it failed.
        status: The expected status.
        text: Text expected in the detail.

    Returns:
        None.
    """
    with mock.patch.object(system, 'lidar_streams', return_value=streaming), \
            mock.patch.object(system, '_run', return_value=ping):
        items = updater._check_lidars()
    assert [i.key for i in items] == ['right_lidar', 'left_lidar']
    assert all(i.status == status and text in i.detail for i in items)


@pytest.mark.parametrize('free, status', [(100e9, STATUS_OK), (1e9, STATUS_ERROR)])
def test_disk(updater: SystemUpdater, free: float, status: str) -> None:
    """
    A nearly full disk is an error.

    Args:
        updater: The updater fixture.
        free: Free bytes.
        status: The expected status.

    Returns:
        None.
    """
    with mock.patch.object(system.shutil, 'disk_usage', return_value=mock.Mock(free=free, total=500e9)):
        assert updater._check_disk().status == status
