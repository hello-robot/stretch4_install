"""
Shared model and command line for the stretch_update_* tools.

Every updater reports what it found as a list of UpdateItem, and installs a chosen
subset of them. The command line (run_cli) and the stretch_update GUI are both built
on that, so each tool supports the same modes:

    --check          List available updates and problems, change nothing
    --check --json   The same as JSON, for stretch_system_check
    --auto_install   List what will be installed and ask before installing (the default)
    --yes            Install without asking, answering yes to every question
    --tag TAG        Check or install release TAG instead of the latest versions
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field

# Item states
STATUS_OK = 'ok'                # Installed and current
STATUS_UPDATE = 'update'        # Installed, newer version available
STATUS_MISSING = 'missing'      # Required, not installed
STATUS_OPTIONAL = 'optional'    # Available, not required; installed only when asked for
STATUS_ERROR = 'error'          # A problem an install here can't fix (see detail)
STATUS_INFO = 'info'            # Reported for context only

# States that --auto_install acts on
PENDING_STATUSES = (STATUS_UPDATE, STATUS_MISSING)

# Exit codes of --check
EXIT_UP_TO_DATE = 0
EXIT_FAILED = 1           # A problem was found, or the check could not complete
EXIT_UPDATES = 10         # Updates are available and nothing is wrong

Log = Callable[[str], None]

_COLORS = {'red': '31', 'green': '32', 'yellow': '33', 'blue': '34', 'cyan': '36', 'grey': '90'}


@dataclass
class UpdateItem:
    """
    One thing an updater can report on or install.

    Attributes:
        key: Identifier unique within its updater, used by --only.
        name: Name shown to the user.
        status: One of the STATUS_* values.
        installed: Installed version or state, empty if not installed.
        available: Version or state an install would bring, empty if none.
        detail: One line of explanation.
        group: Heading the item is listed under.
        action: Label for the action that installs it (e.g. 'Install'), empty if none.
        needs_terminal: True when installing needs sudo or prompts, so the GUI runs it in
            a terminal instead of in the background.
    """

    key: str
    name: str
    status: str
    installed: str = ''
    available: str = ''
    detail: str = ''
    group: str = ''
    action: str = ''
    needs_terminal: bool = False

    @property
    def is_pending(self) -> bool:
        """
        Whether --auto_install installs this item.

        Returns:
            True for updates and missing required items.
        """
        return self.status in PENDING_STATUSES


@dataclass
class CheckResult:
    """
    Everything one updater's check found.

    Attributes:
        items: The items found, in display order.
        warnings: Problems with the check itself, e.g. PyPI was unreachable.
        complete: False when part of the check could not run.
    """

    items: list[UpdateItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    complete: bool = True

    def pending(self) -> list[UpdateItem]:
        """
        Items that --auto_install would install.

        Returns:
            The pending items, in display order.
        """
        return [i for i in self.items if i.is_pending]

    def errors(self) -> list[UpdateItem]:
        """
        Items reporting a problem.

        Returns:
            The items whose status is STATUS_ERROR.
        """
        return [i for i in self.items if i.status == STATUS_ERROR]

    def exit_code(self) -> int:
        """
        Exit code for --check.

        Returns:
            EXIT_FAILED if a problem was found or the check was incomplete,
            EXIT_UPDATES if updates are available, else EXIT_UP_TO_DATE.
        """
        if self.errors() or not self.complete:
            return EXIT_FAILED
        return EXIT_UPDATES if self.pending() else EXIT_UP_TO_DATE


class Updater:
    """
    Base class of the stretch_update_* tools.

    Subclasses set the class attributes and implement check() and apply().
    """

    name = ''            # Short identifier, e.g. 'python_packages'
    command = ''         # Console script, e.g. 'stretch_update_python_packages'
    title = ''           # Heading shown to the user, e.g. 'Python Packages'
    description = ''     # One-line --help description

    def __init__(self) -> None:
        """
        Initialize the updater. Subclasses that need state call this first.

        Attributes:
            tag: The release tag to check or install (stretch_update --tag), or None for
                the latest versions. Set by run_cli() before check() is called.
            answers: The answer to each of questions(), by key, set before apply() is
                called. A question without an answer was answered no.

        Returns:
            None.
        """
        self.tag: str | None = None
        self.answers: dict[str, bool] = {}

    def check(self) -> CheckResult:
        """
        Find what is installed and what can be installed. Changes nothing.

        Returns:
            The check result.
        """
        raise NotImplementedError

    def apply(self, items: list[UpdateItem], log: Log) -> bool:
        """
        Install the given items.

        Args:
            items: Items from this updater's latest check() to install.
            log: Called with each line of progress output.

        Returns:
            True if every item installed.
        """
        raise NotImplementedError

    def install_notes(self, items: list[UpdateItem]) -> list[str]:
        """
        Warnings to show before installing, e.g. that the robot server will stop.

        Args:
            items: The items about to be installed.

        Returns:
            Lines to show before the confirmation prompt; empty for none.
        """
        return []

    def questions(self, items: list[UpdateItem]) -> list[tuple[str, str]]:
        """
        Yes/no choices to ask once the install is confirmed, e.g. whether to pip install a clone.

        Args:
            items: The items about to be installed.

        Returns:
            (key, question) pairs. The answers go in self.answers before apply() is called;
            --yes answers yes to all.
        """
        return []


# ==============================================================================
# Helpers for updaters
# ==============================================================================

def pip_env() -> dict[str, str]:
    """
    Environment for running pip against Ubuntu's system Python.

    Returns:
        A copy of the environment with PIP_BREAK_SYSTEM_PACKAGES set.
    """
    return dict(os.environ, PIP_BREAK_SYSTEM_PACKAGES='1')


def run_command(cmd: Sequence[str], log: Log, cwd: str | None = None,
                env: dict[str, str] | None = None, interactive: bool = False) -> bool:
    """
    Run a command, passing each line of its output to log as it arrives.

    Args:
        cmd: The command and its arguments.
        log: Called with each output line.
        cwd: Working directory, or None for the current one.
        env: Environment, or None to inherit this process's.
        interactive: Leave stdin, stdout and stderr attached to the terminal so the
            command can prompt (e.g. for a sudo password). Output then bypasses log.

    Returns:
        True if the command exited with status 0.
    """
    log('$ ' + ' '.join(cmd) + (f'   (in {cwd})' if cwd else ''))
    try:
        if interactive:
            return subprocess.call(list(cmd), cwd=cwd, env=env) == 0
        proc = subprocess.Popen(list(cmd), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert proc.stdout is not None
        for line in proc.stdout:
            log(line.rstrip('\n'))
        return proc.wait() == 0
    except OSError as e:
        log(f'Could not run {cmd[0]}: {e}')
        return False


def _color(text: str, color: str | None = None, bold: bool = False) -> str:
    """
    Wrap text in ANSI color codes when stdout is a terminal.

    Args:
        text: The text to color.
        color: A key of _COLORS, or None for no color.
        bold: Whether to make the text bold.

    Returns:
        The text, colored if stdout is a terminal.
    """
    if not sys.stdout.isatty() or (color is None and not bold):
        return text
    codes = ([_COLORS[color]] if color else []) + (['1'] if bold else [])
    return f'\033[{";".join(codes)}m{text}\033[0m'


_STATUS_STYLE = {
    STATUS_OK: ('✓', 'green', 'up to date'),
    STATUS_UPDATE: ('↑', 'yellow', 'update available'),
    STATUS_MISSING: ('+', 'yellow', 'not installed'),
    STATUS_OPTIONAL: ('·', 'grey', 'available'),
    STATUS_ERROR: ('✗', 'red', 'problem'),
    STATUS_INFO: ('·', None, ''),
}


def format_item(item: UpdateItem) -> str:
    """
    Render one item as a line of terminal output.

    Args:
        item: The item to render.

    Returns:
        The formatted line, without a trailing newline.
    """
    symbol, color, label = _STATUS_STYLE[item.status]
    version = item.installed
    if item.available and item.available != item.installed:
        version = f'{item.installed or "—"} → {item.available}'
    parts = [item.name]
    if version:
        parts.append(version)
    text = '  '.join(parts)
    note = item.detail or label
    if note == item.installed:
        note = ''
    line = f'  {_color(symbol, color, bold=True)} {text}'
    if note:
        line += _color(f'  ({note})', color if item.status != STATUS_OK else 'grey')
    return line


def print_result(updater: Updater, result: CheckResult) -> None:
    """
    Print a check result grouped under the updater's title and item groups.

    Args:
        updater: The updater that produced the result.
        result: The check result to print.

    Returns:
        None.
    """
    print(_color(f'\n{updater.title}', 'cyan', bold=True))
    group = None
    for item in result.items:
        if item.group != group:
            group = item.group
            if group:
                print(_color(f' {group}', bold=True))
        print(format_item(item))
    if not result.items:
        print('  (nothing found)')
    for warning in result.warnings:
        print(_color(f'  ! {warning}', 'yellow'))


def result_to_json(updater: Updater, result: CheckResult) -> dict:
    """
    Serialize a check result for --check --json.

    Args:
        updater: The updater that produced the result.
        result: The check result.

    Returns:
        A JSON-serializable dict with the updater's identity, items, warnings and summary.
    """
    return {
        'updater': updater.name,
        'command': updater.command,
        'title': updater.title,
        'complete': result.complete,
        'exit_code': result.exit_code(),
        'warnings': result.warnings,
        'items': [asdict(i) | {'pending': i.is_pending} for i in result.items],
    }


def confirm(question: str) -> bool:
    """
    Ask a yes/no question on the terminal, defaulting to no.

    Args:
        question: The question, without the [y/N] suffix.

    Returns:
        True if the user answered yes. False when stdin is not a terminal.
    """
    if not sys.stdin.isatty():
        print(f'{question} [y/N] (no terminal to answer: pass --yes to install without asking)')
        return False
    try:
        return input(f'{question} [y/N] ').strip().lower() in ('y', 'yes')
    except EOFError:
        return False


# ==============================================================================
# Command line
# ==============================================================================

def build_parser(updater: Updater) -> argparse.ArgumentParser:
    """
    Build the argument parser shared by every stretch_update_* tool.

    Args:
        updater: The updater the parser is for.

    Returns:
        The parser.
    """
    parser = argparse.ArgumentParser(
        prog=updater.command, description=updater.description,
        epilog=f'With no options, {updater.command} behaves like --auto_install.')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true',
                      help='Show available updates and problems, change nothing. Exit status: 0 up to date, '
                           f'{EXIT_UPDATES} updates available, {EXIT_FAILED} problem found or check incomplete')
    mode.add_argument('--auto_install', action='store_true',
                      help='Show what will be installed, ask to confirm, then install it')
    parser.add_argument('-y', '--yes', action='store_true',
                        help='Install without asking, answering yes to every question (implies --auto_install)')
    parser.add_argument('--json', action='store_true', help='With --check, print the result as JSON')
    parser.add_argument('--only', nargs='+', metavar='KEY',
                        help='Install only these items (keys as listed by --check --json), '
                             'including optional ones')
    parser.add_argument('--tag', metavar='TAG',
                        help='Check or install release TAG (e.g. v2026.12.9_1, see stretch_update --list-tags) '
                             'instead of the latest versions')
    return parser


def select_items(result: CheckResult, only: list[str] | None) -> list[UpdateItem]:
    """
    Pick the items to install.

    Args:
        result: The latest check result.
        only: Item keys requested with --only, or None for every pending item.

    Returns:
        The items to install, in display order.
    """
    if only is None:
        return result.pending()
    wanted = set(only)
    return [i for i in result.items if i.key in wanted and i.action]


def install(updater: Updater, items: list[UpdateItem], assume_yes: bool) -> int:
    """
    Show the install plan, confirm it, and install.

    Args:
        updater: The updater to install with.
        items: The items to install.
        assume_yes: Skip the confirmation prompt.

    Returns:
        Process exit status: 0 on success or when there is nothing to install,
        1 if declined or any install failed.
    """
    if not items:
        print(_color(f'\nNothing to install for {updater.title.lower()}.', 'green', bold=True))
        return 0
    print(_color('\nWill install:', bold=True))
    for item in items:
        print(format_item(item))
    for note in updater.install_notes(items):
        print(_color(f'  ! {note}', 'yellow'))
    if not assume_yes and not confirm('\nProceed?'):
        print('Nothing installed.')
        return 1
    updater.answers = {key: assume_yes or confirm(question) for key, question in updater.questions(items)}
    ok = updater.apply(items, print)
    if ok:
        print(_color(f'\n{updater.title}: installed.', 'green', bold=True))
    else:
        print(_color(f'\n{updater.title}: one or more installs failed (see above).', 'red', bold=True))
    return 0 if ok else 1


def run_cli(updater: Updater, argv: Sequence[str] | None = None) -> int:
    """
    Run an updater from the command line.

    Args:
        updater: The updater to run.
        argv: Arguments, or None to use sys.argv.

    Returns:
        Process exit status.
    """
    parser = build_parser(updater)
    args = parser.parse_args(argv)
    if args.json and not args.check:
        parser.error('--json is only valid with --check')
    if args.check and args.yes:
        parser.error('--yes installs; it cannot be combined with --check')
    if args.tag is not None:
        from stretch4_install.releases import is_release_tag
        if not is_release_tag(args.tag):
            parser.error(f'--tag {args.tag}: release tags look like v2026.12.9_1')
        updater.tag = args.tag

    if not args.json:
        print(f'Checking {updater.title.lower()}...')
    result = updater.check()

    if args.check:
        if args.json:
            print(json.dumps(result_to_json(updater, result), indent=2))
        else:
            print_result(updater, result)
            pending = result.pending()
            if pending:
                print(_color(f'\n{len(pending)} update(s) available. Install with: {updater.command} --auto_install',
                             'yellow', bold=True))
            elif result.exit_code() == EXIT_UP_TO_DATE:
                print(_color('\nEverything is up to date.', 'green', bold=True))
        return result.exit_code()

    print_result(updater, result)
    items = select_items(result, args.only)
    return install(updater, items, args.yes)
