"""Console scripts of hello-robot-stretch4-install."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys

from stretch4_install.paths import SCRIPTS_DIR


def _run_script(name: str) -> int:
    """
    Run one of the packaged shell scripts with this process's arguments.

    The script is run through bash, since package installs don't always keep the
    executable bit.

    Args:
        name: File name of the script in the scripts folder.

    Returns:
        The script's exit status.
    """
    return subprocess.call(['bash', str(SCRIPTS_DIR / name), *sys.argv[1:]])


def stretch_install_new_robot() -> int:
    """
    Entry point of stretch_install_new_robot: install the full Stretch software stack on a fresh OS.

    Returns:
        Process exit status.
    """
    return _run_script('stretch_install_new_robot.sh')


def stretch_install_new_user() -> int:
    """
    Entry point of stretch_install_new_user: set up an Ubuntu user for the robot.

    Returns:
        Process exit status.
    """
    return _run_script('stretch_install_new_user.sh')


def stretch_install_system() -> int:
    """
    Entry point of stretch_install_system: check and fix the computer's setup for the robot.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.system import main
    return main()


def stretch_update_python_packages() -> int:
    """
    Entry point of stretch_update_python_packages.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.python_packages import main
    return main()


def stretch_update_ros_workspace() -> int:
    """
    Entry point of stretch_update_ros_workspace.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.ros_workspace import main
    return main()


def stretch_update_firmware() -> int:
    """
    Entry point of stretch_update_firmware.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.firmware import main
    return main()


def stretch_update_services() -> int:
    """
    Entry point of stretch_update_services.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters.services import main
    return main()


def _run_each(commands: list[str], extra: list[str], capture_json: bool = False) -> tuple[int, list[dict]]:
    """
    Run each of stretch_update's tools in a separate process, in order.

    Separate processes let each tool run with whatever the previous one installed,
    e.g. a newer stretch4_body before the firmware check.

    Args:
        commands: The tools to run.
        extra: Arguments passed to every tool.
        capture_json: Collect each tool's JSON output instead of letting it print.

    Returns:
        A tuple of the worst exit status (1 beats 10 beats 0) and, with capture_json,
        the decoded JSON of each tool.
    """
    worst, results = 0, []
    for command in commands:
        exe = shutil.which(command)
        if exe is None:
            # Looked up here, since the Python packages step can replace the tools
            if '--tag' in extra:
                print(f'\n{command} is not part of this release: skipped.', flush=True)
                continue
            problem = (f'{command} not found. Reinstall the update tools: '
                       'python3 -m pip install -U hello-robot-stretch4-install')
            if capture_json:
                results.append({'command': command, 'exit_code': 1, 'items': [], 'complete': False,
                                'warnings': [problem]})
            else:
                print(f'\n{problem}', flush=True)
            worst = 1
            continue
        if capture_json:
            res = subprocess.run([exe, *extra], capture_output=True, text=True)
            try:
                results.append(json.loads(res.stdout))
            except json.JSONDecodeError:
                results.append({'command': command, 'exit_code': 1, 'items': [], 'complete': False,
                                'warnings': [(res.stderr or res.stdout).strip()[-500:] or f'{command} failed']})
            code = res.returncode
        else:
            print(f'\n========== {command} {" ".join(extra)} ==========', flush=True)
            code = subprocess.call([exe, *extra])
        if code not in (0, 10):
            worst = 1
        elif code == 10 and worst == 0:
            worst = 10
    return worst, results


def _list_tags() -> int:
    """
    Print the release tags, newest first.

    Returns:
        Process exit status: 0, or 1 if GitHub could not be reached.
    """
    from stretch4_install.releases import list_release_tags
    try:
        tags = list_release_tags()
    except (OSError, ValueError) as e:
        print(f"Couldn't list the releases from GitHub: {e}")
        return 1
    if not tags:
        print('No releases found.')
    for tag in tags:
        print(tag)
    return 0


def _check_tag_exists(tag: str) -> str | None:
    """
    Confirm a release tag exists before every tool is run with it.

    Args:
        tag: The requested tag.

    Returns:
        None if the tag is a release, else the reason it can't be installed.
    """
    from stretch4_install.releases import is_release_tag, list_release_tags
    if not is_release_tag(tag):
        return f'{tag} is not a release tag: they look like v2026.12.9_1.'
    try:
        tags = list_release_tags()
    except (OSError, ValueError) as e:
        return f"Couldn't list the releases from GitHub: {e}"
    if tag not in tags:
        return f'There is no release {tag}. List them with: stretch_update --list-tags'
    return None


def stretch_update() -> int:
    """
    Entry point of stretch_update: a GUI for every update, or --auto_install / --check
    to run all the stretch_update_* tools and stretch_install_system from the terminal.

    --tag installs a release: each tool runs with --auto_install --tag. The Python
    packages go first, so stretch4_install itself is at the release before the other
    tools run. --list-tags lists the releases. --undo_tag returns the repos --tag moved to
    where they were: the Python packages go last, since that may move stretch4_install itself
    to a version whose tools can't undo.

    Returns:
        Process exit status.
    """
    from stretch4_install.updaters import all_updaters
    updaters = all_updaters()
    commands = [u.command for u in updaters]
    parser = argparse.ArgumentParser(
        prog='stretch_update',
        description='Update the Stretch 4 software: Python packages, the ROS 2 workspace, services and firmware, and '
                    'repair the computer\'s setup. '
                    'Opens a GUI unless --check, --auto_install, --tag, --undo_tag or --list-tags is given.',
        epilog='Each part can also be updated on its own with: ' + ', '.join(commands))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='Run every tool with --check')
    mode.add_argument('--auto_install', action='store_true',
                      help='Run every tool with --auto_install: each lists what it will install and asks to confirm')
    mode.add_argument('--tag', metavar='TAG',
                      help='Install release TAG (e.g. v2026.12.9_1) instead of the latest versions: run every tool '
                           'with --auto_install --tag TAG. Run stretch_update --auto_install afterwards to go back '
                           'to the latest, or --undo_tag to go back to where the repos were')
    mode.add_argument('--undo_tag', action='store_true',
                      help='Return each repo that --tag moved to a release to the branch or commit it was on before, '
                           'then reinstall its Python package or rebuild the ROS 2 workspace. Firmware is not changed')
    mode.add_argument('--list-tags', action='store_true', help='List the releases, newest first')
    parser.add_argument('-y', '--yes', action='store_true',
                        help='With --auto_install, --tag or --undo_tag, go ahead without asking')
    parser.add_argument('--json', action='store_true', help='With --check, print one JSON list of every result')
    args = parser.parse_args()

    if args.yes and not (args.auto_install or args.tag or args.undo_tag):
        parser.error('--yes is only valid with --auto_install, --tag or --undo_tag')
    if args.json and not args.check:
        parser.error('--json is only valid with --check')

    if args.check:
        if args.json:
            code, results = _run_each(commands, ['--check', '--json'], capture_json=True)
            print(json.dumps(results, indent=2))
            return code
        code, _ = _run_each(commands, ['--check'])
        return code
    if args.auto_install:
        code, _ = _run_each(commands, ['--auto_install'] + (['--yes'] if args.yes else []))
        return code
    if args.undo_tag:
        undo = [u.command for u in reversed(updaters) if u.can_undo_tag]
        code, _ = _run_each(undo, ['--auto_install', '--undo_tag'] + (['--yes'] if args.yes else []))
        print('\nFirmware and services are not changed by --undo_tag.')
        return code
    if args.list_tags:
        return _list_tags()
    if args.tag:
        problem = _check_tag_exists(args.tag)
        if problem:
            print(problem)
            return 1
        code, _ = _run_each(commands, ['--auto_install', '--tag', args.tag] + (['--yes'] if args.yes else []))
        return code

    try:
        from stretch4_install.gui import main as gui_main
    except ImportError:
        print('The stretch_update GUI needs Tk (sudo apt install python3-tk). '
              'Use stretch_update --check or --auto_install from the terminal instead.')
        return 1
    return gui_main()
