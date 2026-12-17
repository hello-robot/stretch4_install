"""
Compares the ufw firewall's rules with the ones Stretch needs.

The needed rules are read out of stretch_configure_firewall.sh, the script that sets
the firewall up, so the whitelist is only written down there.
"""

from __future__ import annotations

import configparser
import glob
import ipaddress
import re
import shlex
from dataclasses import dataclass

_RE_ASSIGNMENT = re.compile(r'^([A-Z][A-Z0-9_]*)=("[^"]*"|[^\s#"]*)', re.M)
_RE_ALLOW_LINE = re.compile(r'^\s*sudo (ufw allow .+?)(?:\s*&?>.*)?$', re.M)
_RE_VARIABLE = re.compile(r'\$\{?([A-Za-z_]\w*)\}?')


@dataclass(frozen=True)
class UfwRule:
    """
    An incoming ufw rule. A field that is None matches anything.

    Attributes:
        action: 'allow', 'deny', 'reject' or 'limit'.
        interface: The interface the traffic arrives on.
        protocol: 'tcp' or 'udp'.
        source: The sender's IP address or network.
        ports: The destination ports, as inclusive ranges.
        comment: The rule's comment.
    """

    action: str
    interface: str | None = None
    protocol: str | None = None
    source: str | None = None
    ports: tuple[tuple[int, int], ...] | None = None
    comment: str = ''

    def covers(self, other: UfwRule) -> bool:
        """
        Whether this rule matches all of the traffic that another matches.

        Args:
            other: The other rule.

        Returns:
            True if it does.
        """
        for mine, theirs in ((self.interface, other.interface), (self.protocol, other.protocol)):
            if mine is not None and mine != theirs:
                return False
        if self.source is not None:
            if other.source is None:
                return False
            mine, theirs = (ipaddress.ip_network(s, strict=False) for s in (self.source, other.source))
            if mine.version != theirs.version or not theirs.subnet_of(mine):
                return False
        if self.ports is not None:
            if other.ports is None:
                return False
            return all(any(lo <= start and end <= hi for lo, hi in self.ports) for start, end in other.ports)
        return True

    def __str__(self) -> str:
        """
        Describe the traffic the rule matches.

        Returns:
            E.g. 'port 2368/udp from 192.168.1.201 on enp86s0'.
        """
        ports = 'all ports' if self.ports is None else 'port ' + ','.join(
            str(lo) if lo == hi else f'{lo}:{hi}' for lo, hi in self.ports)
        text = ports + (f'/{self.protocol}' if self.protocol else '')
        if self.source:
            text += f' from {self.source}'
        if self.interface:
            text += f' on {self.interface}'
        return text


def _parse_ports(text: str) -> tuple[tuple[int, int], ...]:
    """
    Parse ufw's port syntax.

    Args:
        text: Ports and ranges, e.g. '80,443' or '319:320'.

    Returns:
        The inclusive ranges. Raises ValueError if a port isn't a number.
    """
    ranges = []
    for part in text.split(','):
        lo, _, hi = part.partition(':')
        ranges.append((int(lo), int(hi or lo)))
    return tuple(ranges)


def load_app_profiles(directory: str = '/etc/ufw/applications.d') -> dict[str, list[str]]:
    """
    Read the ports of each ufw application profile.

    Args:
        directory: The folder of profiles.

    Returns:
        A mapping such as {'OpenSSH': ['22/tcp']}.
    """
    profiles = {}
    for path in glob.glob(f'{directory}/*'):
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read(path)
        except (configparser.Error, UnicodeDecodeError):
            continue
        for name in parser.sections():
            profiles[name] = parser.get(name, 'ports', fallback='').split('|')
    return profiles


def parse_rule(command: str, profiles: dict[str, list[str]] | None = None) -> list[UfwRule]:
    """
    Parse one `ufw allow|deny|reject|limit ...` command.

    Args:
        command: The command, as typed or as printed by `ufw show added`.
        profiles: load_app_profiles()' result, to resolve rules that name an application.

    Returns:
        The rules it makes: several for an application with several ports, and none for a command
        that isn't an incoming rule or that matches on something this module doesn't model
        (a source port or a destination address).
    """
    try:
        tokens = shlex.split(command)
    except ValueError:
        return []
    if len(tokens) < 3 or tokens[0] != 'ufw' or tokens[1] not in ('allow', 'deny', 'reject', 'limit'):
        return []
    action, rest = tokens[1], iter(tokens[2:])
    interface = protocol = source = comment = port = app = None
    side = 'to'
    for token in rest:
        if token in ('in', 'log', 'log-all'):
            continue
        if token == 'out':
            return []
        if token == 'on':
            interface = next(rest, None)
        elif token == 'proto':
            protocol = next(rest, None)
        elif token == 'comment':
            comment = next(rest, None)
        elif token in ('from', 'to'):
            side, address = token, next(rest, None)
            if address != 'any':
                if side == 'to':
                    return []
                source = address
        elif token in ('port', 'app'):
            if side == 'from':
                return []
            value = next(rest, None)
            port, app = (value, app) if token == 'port' else (port, value)
        elif token[0].isdigit():
            port = token    # short syntax: 22/tcp
        else:
            app = token     # short syntax: OpenSSH

    specs = [port]
    if app is not None:
        specs = (profiles or {}).get(app, [])
    rules = []
    for spec in specs:
        ports, spec_protocol = None, protocol
        try:
            if spec is not None:
                numbers, _, suffix = spec.partition('/')
                ports = _parse_ports(numbers)
                spec_protocol = suffix or protocol
            if source is not None:
                ipaddress.ip_network(source, strict=False)
        except ValueError:
            continue
        rules.append(UfwRule(action, interface, spec_protocol, source, ports, comment or ''))
    return rules


def parse_show_added(text: str, profiles: dict[str, list[str]] | None = None) -> list[UfwRule]:
    """
    Parse the output of `ufw show added`.

    Args:
        text: The output.
        profiles: load_app_profiles()' result.

    Returns:
        The rules, in the order ufw applies them.
    """
    return [rule for line in text.splitlines() for rule in parse_rule(line, profiles)]


def script_variables(script: str) -> dict[str, str]:
    """
    Read the constants assigned at the top level of stretch_configure_firewall.sh.

    Args:
        script: The script's text.

    Returns:
        A mapping from each constant to its value, e.g. {'NUC_IP': '192.168.1.2'}.
    """
    return {name: value.strip('"') for name, value in _RE_ASSIGNMENT.findall(script)}


def parse_whitelist(script: str, interface: str) -> list[UfwRule]:
    """
    The rules that stretch_configure_firewall.sh adds.

    Args:
        script: The script's text.
        interface: The internal Ethernet interface, which the script finds at run time.

    Returns:
        The rules.

    Raises:
        ValueError: If the script has no rules, or has one that can't be parsed. Checking only part
            of the whitelist would pass a firewall that blocks the rest.
    """
    variables = {**script_variables(script), 'ETH_IFACE': interface}
    whitelist = []
    for line in _RE_ALLOW_LINE.findall(script):
        # An unknown variable is left as it is, and then fails to parse
        command = _RE_VARIABLE.sub(lambda m: variables.get(m.group(1), m.group(0)), line)
        rules = parse_rule(command)
        if not rules or '$' in command:
            raise ValueError(f'could not parse "{line}"')
        whitelist += rules
    if not whitelist:
        raise ValueError('no "ufw allow" lines found')
    return whitelist


def first_match(needed: UfwRule, rules: list[UfwRule]) -> UfwRule | None:
    """
    The rule that decides what happens to some traffic: as in ufw, the first that matches.

    Args:
        needed: The traffic.
        rules: The firewall's rules, in order.

    Returns:
        The rule, or None if none matches and the default policy applies.
    """
    return next((rule for rule in rules if rule.covers(needed)), None)
