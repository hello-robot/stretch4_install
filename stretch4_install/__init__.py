"""Installation and update tools for the Stretch 4 robot."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version('hello-robot-stretch4-install')
except PackageNotFoundError:
    __version__ = 'unknown'
