# Updating Stretch's Software

The `hello-robot-stretch4-install` package provides one tool for each part of Stretch's software, and `stretch_update` to run them all:

| Command | Updates |
|---|---|
| `stretch_update_python_packages` | The Stretch 4 Python packages (`hello-robot-stretch4-*`) from PyPI, and the git repos in `~/repos` |
| `stretch_update_ros_workspace` | The ROS 2 workspace (`~/ament_ws`): creates it, or pulls its repos and rebuilds it |
| `stretch_update_services` | The Stretch Body Server daemon, the Stretch tray, the ROS 2 zenoh router, lidar PTP time sync and the robot power configuration |
| `stretch_update_firmware` | The firmware of every board in the robot, flashed with `REx_firmware_updater` |
| `stretch_update` | All of the above. Opens a GUI unless `--check` or `--auto_install` is given |

Install or update the tools with:

```bash
python3 -m pip install -U hello-robot-stretch4-install
```

## Checking for updates

```bash
stretch_update --check
```

or, for one part only, e.g. `stretch_update_firmware --check`. Checking changes nothing, and does not stop the robot server: firmware versions are read through it.

`--check` exits with status 0 when everything is up to date, 10 when updates are available, and 1 when a problem was found or the check could not complete. Add `--json` for machine-readable output; `stretch_system_check` uses this.

## Installing updates

Open the GUI to see every update and install them one at a time or all at once:

```bash
stretch_update
```

Or from the terminal, run a tool with no options (or `--auto_install`). It lists what it will install and asks you to confirm. Add `--yes` to install without asking:

```bash
stretch_update --auto_install          # every tool, in order
stretch_update_services --auto_install --yes
```

`stretch_update --auto_install` runs the tools in this order: Python packages first, since a newer `stretch4_body` may recommend newer firmware; the ROS workspace before the services, since the zenoh router runs from it; and firmware last.

Flashing firmware stops the robot server and starts it again afterwards. Keep the robot powered on until it finishes.

## Power configuration and power board firmware

The robot power configuration routes the computer's shutdown, reboot and sleep through the robot's power board. It requires power board firmware `hello_pimu2_v0.1.38p13` or newer. With older firmware, `stretch_update_services` reports a problem and does not apply the power configuration. Update the firmware first:

```bash
stretch_update_firmware
stretch_update_services
```

------
<div align="center"> All materials are Copyright 2020-2026 by Hello Robot Inc. Hello Robot and Stretch are registered trademarks.</div>
