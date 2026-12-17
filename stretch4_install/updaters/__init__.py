"""The stretch_update_* updaters and stretch_install_system, in the order stretch_update runs them."""

from __future__ import annotations

from stretch4_install.updaters.base import Updater


def all_updaters() -> list[Updater]:
    """
    Instantiate every updater, in install order.

    Python packages come first, since a newer stretch4_body can recommend newer firmware;
    the ROS workspace precedes the services, since the zenoh router runs from it; the
    system setup follows the packages, which can bring newer settings for it; firmware
    comes last, since flashing stops the robot server.

    Returns:
        One instance of each updater.
    """
    from stretch4_install.updaters.firmware import FirmwareUpdater
    from stretch4_install.updaters.python_packages import PythonPackagesUpdater
    from stretch4_install.updaters.ros_workspace import RosWorkspaceUpdater
    from stretch4_install.updaters.services import ServicesUpdater
    from stretch4_install.updaters.system import SystemUpdater
    return [PythonPackagesUpdater(), RosWorkspaceUpdater(), ServicesUpdater(), SystemUpdater(),
            FirmwareUpdater()]
