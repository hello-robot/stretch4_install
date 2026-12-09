"""Locations of the shell scripts and data files shipped inside this package."""

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = PACKAGE_DIR / 'scripts'
FACTORY_DIR = PACKAGE_DIR / 'factory'

SUPPORTED_OS_VERSIONS = ('24.04',)


def os_version() -> str | None:
    """
    Read the Ubuntu release of this computer from /etc/os-release.

    Returns:
        The VERSION_ID (e.g. '24.04'), or None if it can't be read.
    """
    try:
        with open('/etc/os-release') as f:
            for line in f:
                if line.startswith('VERSION_ID='):
                    return line.split('=', 1)[1].strip().strip('"')
    except OSError:
        pass
    return None


def factory_os_dir() -> Path:
    """
    Directory of the factory scripts for this computer's Ubuntu release.

    Falls back to the newest supported release when the OS can't be identified, so
    checks still run on development machines.

    Returns:
        The path of factory/<release>.
    """
    release = os_version()
    if release not in SUPPORTED_OS_VERSIONS:
        release = SUPPORTED_OS_VERSIONS[-1]
    return FACTORY_DIR / release


def home_path(*parts: str) -> str:
    """
    Build a path inside the current user's home directory.

    Args:
        *parts: Path components below the home directory.

    Returns:
        The absolute path.
    """
    return os.path.join(os.path.expanduser('~'), *parts)
