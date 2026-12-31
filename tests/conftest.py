"""Fixtures shared by every test."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def state_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """
    Keep the --undo_tag records the tests make out of the user's home directory.

    Args:
        tmp_path_factory: Pytest's temporary directories.
        monkeypatch: Pytest's patcher.

    Returns:
        The folder used as $XDG_STATE_HOME.
    """
    path = tmp_path_factory.mktemp('state')
    monkeypatch.setenv('XDG_STATE_HOME', str(path))
    return path
