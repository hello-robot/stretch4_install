"""Tests that the package ships its console scripts and every file its tools run."""

import fnmatch
import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from stretch4_install.paths import FACTORY_DIR, PACKAGE_DIR, SCRIPTS_DIR, factory_os_dir
from stretch4_install.updaters import all_updaters

REPO_ROOT = PACKAGE_DIR.parent
EXPECTED_SCRIPTS = {
    'stretch_install_new_robot',
    'stretch_install_new_user',
    'stretch_install_system',
    'stretch_update',
    'stretch_update_python_packages',
    'stretch_update_ros_workspace',
    'stretch_update_firmware',
    'stretch_update_services',
}
SHELL_SCRIPTS = sorted(PACKAGE_DIR.rglob('*.sh')) + sorted(REPO_ROOT.glob('*.sh'))


def load_pyproject() -> dict:
    """
    Read the repo's pyproject.toml.

    Returns:
        The decoded TOML. The test is skipped on Python < 3.11, which has no tomllib.
    """
    tomllib = pytest.importorskip('tomllib')
    return tomllib.loads((REPO_ROOT / 'pyproject.toml').read_text())


def test_console_scripts_resolve() -> None:
    """
    Every console script is declared and points at a callable.

    Returns:
        None.
    """
    scripts = load_pyproject()['project']['scripts']
    assert set(scripts) == EXPECTED_SCRIPTS
    for name, target in scripts.items():
        module, func = target.split(':')
        assert callable(getattr(importlib.import_module(module), func)), name


def test_updater_commands_are_console_scripts() -> None:
    """
    Each updater's command, which stretch_update and stretch_system_check run, is a console script.

    Returns:
        None.
    """
    assert {u.command for u in all_updaters()} <= EXPECTED_SCRIPTS


def test_package_data_covers_every_file() -> None:
    """
    Every file under scripts/ and factory/ matches a package-data glob, so the wheel ships it.

    Returns:
        None.
    """
    globs = load_pyproject()['tool']['setuptools']['package-data']['stretch4_install']
    for path in [*SCRIPTS_DIR.rglob('*'), *FACTORY_DIR.rglob('*')]:
        if path.is_file() and '__pycache__' not in path.parts:
            rel = path.relative_to(PACKAGE_DIR).as_posix()
            # fnmatch's '*' also matches '/', so compare depths too
            assert any(fnmatch.fnmatch(rel, g) and rel.count('/') == g.count('/') for g in globs), rel


@pytest.mark.parametrize('name', [
    'stretch_power_config.sh',
    'stretch_install_zenoh_router.sh',
    'stretch_create_ament_workspace.sh',
    'stretch-ros2-zenoh-router.service',
    'stretch_install_wifi_setup.sh',
    'stretch-wifi-setup.service',
    'wifi_setup/stretch_wifi_setup.py',
    'wifi_setup/index.html',
    'wifi_setup/wifi_setup.conf',
    'stretch_ros2_jazzy.repos',
    'background_services_installer.sh',
    'stretch_configure_firewall.sh',
])
def test_factory_files_exist(name: str) -> None:
    """
    The factory files the updaters run are in the package.

    Args:
        name: File name in factory/<Ubuntu release>.

    Returns:
        None.
    """
    assert (factory_os_dir() / name).is_file()


def test_moved_scripts_exist() -> None:
    """
    The install scripts and stretch_copy_calibration.sh are at their new locations.

    Returns:
        None.
    """
    assert (SCRIPTS_DIR / 'stretch_install_new_robot.sh').is_file()
    assert (SCRIPTS_DIR / 'stretch_install_new_user.sh').is_file()
    assert (FACTORY_DIR / 'stretch_copy_calibration.sh').is_file()


@pytest.mark.parametrize('script', SHELL_SCRIPTS, ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_shell_script_syntax(script: Path) -> None:
    """
    Every shell script parses (bash -n reads it without running it).

    Args:
        script: Path of the script.

    Returns:
        None.
    """
    res = subprocess.run(['bash', '-n', str(script)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize('shim', ['stretch_install_new_robot.sh', 'stretch_install_new_user.sh'])
def test_root_shims_point_at_packaged_scripts(shim: str) -> None:
    """
    The repo-root scripts, used on a fresh OS without pip, exec a script that exists.

    Args:
        shim: File name of the root script.

    Returns:
        None.
    """
    text = (REPO_ROOT / shim).read_text()
    target = re.search(r'/(stretch4_install/scripts/\S+?\.sh)', text)
    assert target, f'{shim} does not exec a packaged script'
    assert (REPO_ROOT / target.group(1)).is_file()


def test_new_robot_help() -> None:
    """
    stretch_install_new_robot.sh -h prints its usage and exits without installing anything.

    Returns:
        None.
    """
    res = subprocess.run(['bash', str(REPO_ROOT / 'stretch_install_new_robot.sh'), '-h'],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    assert res.returncode == 0
    assert 'Usage:' in res.stdout


@pytest.mark.parametrize('args, message', [
    (['-u'], 'Invalid option: -u'),                         # Updating is stretch_update's job
    (['-m', 'stretch-se4', '-i', '1234'], 'Invalid option: -m'),
    (['-H', 'stretch-re2-1234'], 'does not match required format stretch-se4-XXXX'),
    (['-i', '12'], 'does not match required format stretch-se4-XXXX'),
])
def test_new_robot_rejects_bad_arguments(args: list[str], message: str) -> None:
    """
    stretch_install_new_robot.sh exits 1 before installing anything on removed options or non-Stretch 4 fleet IDs.

    Args:
        args: The script's arguments.
        message: Text expected in its output.

    Returns:
        None.
    """
    env = {k: v for k, v in os.environ.items() if k not in ('SETUP_FLEET_ID', 'SETUP_FLEET_NUMBER')}
    res = subprocess.run(['bash', str(REPO_ROOT / 'stretch_install_new_robot.sh'), *args], capture_output=True,
                         text=True, stdin=subprocess.DEVNULL, timeout=30, env=env)
    assert res.returncode == 1
    assert message in res.stdout + res.stderr


def test_power_config_status_is_read_only() -> None:
    """
    stretch_power_config.sh --status runs without root and exits 0, 3 or 4.

    Returns:
        None.
    """
    res = subprocess.run(['bash', str(factory_os_dir() / 'stretch_power_config.sh'), '--status'],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    assert res.returncode in (0, 3, 4), res.stdout + res.stderr
    assert res.stdout.strip()


def test_no_third_party_imports() -> None:
    """
    The package imports only the standard library at module level, so it runs on a fresh OS.

    stretch4_body and Tk are imported inside functions, where their absence is handled.

    Returns:
        None.
    """
    allowed = set(sys.stdlib_module_names) | {'stretch4_install', '__future__'}
    for path in PACKAGE_DIR.rglob('*.py'):
        if path.name == 'gui.py':
            continue    # Imports tkinter; stretch_update catches the ImportError
        for line in path.read_text().splitlines():
            m = re.match(r'(?:from|import) (\w+)', line)
            if m:
                assert m.group(1) in allowed, f'{path.name}: {line}'


@pytest.mark.parametrize('module', ['stretch4_install.factory.REx_create_git_release',
                                    'stretch4_install.updaters.firmware_source'])
def test_module_tools_run(module: str) -> None:
    """
    The tools run with python3 -m (they aren't console scripts) and show their help.

    Args:
        module: The module to run.

    Returns:
        None.
    """
    res = subprocess.run([sys.executable, '-m', module, '--help'], capture_output=True, text=True, timeout=30,
                         cwd=REPO_ROOT, stdin=subprocess.DEVNULL)
    assert res.returncode == 0, res.stderr
    assert module in res.stdout


def test_wheel_excludes_bytecode() -> None:
    """
    factory/ is importable, so the package-data globs would ship its __pycache__ without the exclusion.

    Returns:
        None.
    """
    assert '*.pyc' in load_pyproject()['tool']['setuptools']['exclude-package-data']['stretch4_install']
