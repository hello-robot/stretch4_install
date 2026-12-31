# Updating Stretch's Software

The `hello-robot-stretch4-install` package provides one tool for each part of Stretch's software, and `stretch_update` to run them all:

| Command | Updates |
|---|---|
| `stretch_update_python_packages` | The Stretch 4 Python packages (`hello-robot-stretch4-*`, `hello-robot-stretch4-install` itself included) from PyPI, and pulls the git repos in `~/repos`, the `~/stretch4_install` clone and the clones that editable installs run from |
| `stretch_update_ros_workspace` | The ROS 2 workspace (`~/ament_ws`): creates it, or pulls its repos and rebuilds it. Hello Robot's other ROS 2 repos can be cloned into its `src` folder |
| `stretch_update_services` | The Stretch Body Server daemon, the Stretch tray, the ROS 2 zenoh router, lidar PTP time sync, the [Wi-Fi setup access point](./wifi_setup.md) and the robot power configuration |
| `stretch_update_firmware` | The firmware of every board in the robot, flashed with `REx_firmware_updater` |
| `stretch_install_system` | The computer's setup: network settings, routes and firewall (see [below](#checking-the-computers-setup)) |
| `stretch_update` | All of the above. Opens a GUI unless `--check`, `--auto_install`, `--tag`, `--undo_tag`  or `--list-tags` is given |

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

Or from the terminal, run a tool with no options (or `--auto_install`). It lists what it will install as a checklist with every item checked: move with ↑/↓, press space to uncheck what you don't want (or check it again), `a` to check or uncheck everything, enter to install the checked items, or `q` to cancel. Without a terminal, e.g. when its output is piped, it lists everything and asks you to confirm instead. Add `--yes` to install everything without asking:

```bash
stretch_update --auto_install          # every tool, in order
stretch_update_services --auto_install --yes
```

`stretch_update --auto_install` runs the tools in this order: Python packages first, since a newer `stretch4_body` may recommend newer firmware; the ROS workspace before the services, since the zenoh router runs from it; then the computer's setup; and firmware last.

Git repos are pulled when they're behind their remote. A package pip installed in editable mode (`pip install -e`) is listed with the state of the repo it runs from, which is then not listed again under the repos: it shows a Git Pull when the repo is behind. After the pull, the package is reinstalled from the repo, so compiled code (e.g. `stretch4_body`) and its version follow the pull. A repo that isn't on its remote's default branch (e.g. `main`) is switched to it: it is checked out on the default branch and pulled, and an editable install from it is reinstalled. Your other branch is kept. A repo with uncommitted changes is never switched: it is reported as a problem and its update fails until you commit or stash them. A required package that isn't installed (e.g. after `pip uninstall hello-robot-stretch4-body`), but whose clone is in `~/repos`, is listed once, as the package, and installed from that clone as an editable install instead of from PyPI. The clone is first switched to its default branch and pulled when it needs it; one with uncommitted changes on another branch is installed as it is. Cloning a repo from the list of those available on GitHub also asks whether to pip install it from the clone, as an editable install (`pip install -e`), so changes to the clone take effect without reinstalling. The answer defaults to yes: press Enter to install it; `--yes` answers yes.

ROS 2 repos are cloned into the workspace's `src` folder rather than `~/repos`, and the workspace is rebuilt: `stretch_update_ros_workspace` lists them, not `stretch_update_python_packages`. A repo counts as ROS 2 when it is in the workspace's `.repos` file or has a `package.xml`. Which repos have one is cached in `~/.cache/stretch4_install`, and looked up again when a repo is pushed to. If GitHub can't be asked, a repo whose name has a `ros` or `ros2` part (e.g. `stretch4_ros2`) counts as ROS 2.

When `stretch4_body` is updated, you're asked whether to restart the Stretch Body Server (`stretch_body_server --restart`) so it runs the new code. When `stretch4_tray` is updated, you're asked whether to reset the tray to its new default configuration (`stretch_tray --factory_reset`, which backs up the current one). Both are asked before installing and run once the update succeeds; `--yes` answers yes. Neither is asked when the package is being installed for the first time.

Before flashing firmware, manually lower the lift all the way down and stow the wrist: the joints are not held in place while firmware is flashed. Flashing stops the robot server and starts it again afterwards. Keep the robot powered on until it finishes.

## Installing a release

A release is a git tag, e.g. `v2026.12.9_1` (the date, then the day's revision), on every repo the tools install from. Releases pin a robot to a known set of versions, e.g. for testing a staging environment. List them, newest first, and install one with:

```bash
stretch_update --list-tags
stretch_update --tag v2026.12.9_1           # add --yes to install without asking
```

This runs every tool with `--auto_install --tag v2026.12.9_1`. Each tool also takes `--tag` on its own, with `--check` or `--auto_install`.

| Part | With `--tag` |
|---|---|
| Python packages | The core `hello-robot-stretch4-*` packages, `hello-robot-stretch4-install` included, are built from the tag on GitHub rather than installed from PyPI. A package with a clone (the one its editable install runs from, or one in `~/repos` or `~/stretch4_install`) is instead installed from that clone: the tag is checked out there, then it is installed with `pip install -e`. Your branches are kept. A clone with uncommitted changes is reported as a problem and left as it is until you commit or stash them. If an install fails, the clones are put back on the branch they were on. `stretch4_body` and `stretch4_pyhesai_wrapper` are compiled, which takes a while |
| ROS 2 workspace | Each hello-robot repo in the `.repos` file is checked out at the tag, then the workspace is rebuilt. Third-party repos stay on their `.repos` branch |
| Services | Installed from the scripts of the tagged `hello-robot-stretch4-install`, which the Python packages step installs first |
| Computer's setup | Checked against the settings of the tagged `hello-robot-stretch4-install`. Skipped for releases older than `stretch_install_system` |
| Firmware | Built from the tag of `~/repos/stretch_firmware_ii` with its `compile_and_upload.py`, then each board is verified and each stepper gets its calibration written back to flash, as `REx_firmware_updater` does. Each board's version is compared with the one the tag builds, and a board already at that version isn't flashed. The PixArt J3 can't report its version, so it is always offered. `stretch_firmware_ii` is private: without a clone in `~/repos`, the tag is ignored for firmware and the latest release binaries are used, with a warning |

To go back to the latest versions, run `stretch_update --auto_install`: packages built from a release are reinstalled from PyPI, clones at a release tag are switched back to their default branch, pulled and reinstalled, and ROS 2 repos at a release tag are checked out on their `.repos` branch again.

To go back to what you had before the release instead, e.g. a feature branch you were working on and the firmware that went with it, run:

```bash
stretch_update --undo_tag                  # add --yes to restore without asking
```

Before `--tag` moves a repo, the branch or commit it was on is recorded in `~/.local/state/stretch4_install/before_tag.json`. `--undo_tag` checks it out again, in the ROS 2 workspace and in the clones of the Python packages, then rebuilds the workspace and reinstalls the packages from their clones (`pip install -e`). The firmware version of each board is recorded the same way before it is flashed, in `firmware_before_tag.json`, and `--undo_tag` flashes the release binary of that version, then verifies the board and writes a stepper's calibration back. After installing several releases in a row, it goes back to before the first. `stretch_update_python_packages`, `stretch_update_ros_workspace` and `stretch_update_firmware` also take `--undo_tag` on their own; add `--check` to only see what would be restored.

* A repo you have moved off the release since is left as it is, and one with uncommitted changes is reported as a problem until you commit or stash them.
* A board is only flashed if it is still at the release's firmware. Firmware without a release binary (a development build) is reported as a problem, and so is firmware the installed `stretch4_body` doesn't support: undo the Python packages first. The PixArt J3 can't report its version, so it is left as it is.
* Services, repos that `--tag` cloned, and packages built from GitHub because they have no clone aren't undone. Use `stretch_update --auto_install` for those.
* Only releases installed by a version with `--undo_tag` are recorded, and a release from before it was added doesn't have the option once it is installed. In that case check out your branch of `~/stretch4_install` first, or run `stretch_update --auto_install`.

## Services that are installed but not running

When a service is installed and enabled but not running (stopped, or failed after repeated crashes), `stretch_update_services --check` and `stretch_system_check` warn about it and show the command that starts it. Running `stretch_update_services` asks to start it, and starts it again instead of reinstalling it. The Stretch tray runs only in a desktop session, so a stopped tray is not flagged when you are connected only over SSH.

If a service stops again right after it starts, see why with `systemctl --user status <unit>` for the Stretch Body Server daemon and the tray, `systemctl status <unit>` for the zenoh router and the Wi-Fi setup access point, or `REx_ptp_manager --status` for lidar PTP time sync.

## Checking the computer's setup

`stretch_install_system` checks that the computer is still set up the way the install scripts leave it, and repairs it:

```bash
stretch_install_system --check         # changes nothing
stretch_install_system                 # choose what to repair
```

| Checked | Repaired |
|---|---|
| UDP receive buffer for the lidars, and the ARP settings of the internal network | Yes |
| Traffic to the lidars and the Jetson goes through the internal Ethernet connection, not Wi-Fi | Yes |
| The firewall (ufw) lets in everything that `stretch_configure_firewall.sh` allows | Yes. A firewall that is off is turned on |
| Both lidars are streaming. Skipped while a lidar driver is running | No |
| Free disk space | No |

It takes the same options as the `stretch_update_*` tools, and `stretch_system_check` runs it with `--check --json`. `stretch_update` runs it too, and offers the repairs along with the updates; with `--yes` they are made without asking.

Only root can read the firewall's rules. The installer adds a sudoers rule that lets members of the `users` group list them without a password (`ufw show added`, which is read-only). On a robot set up before that rule existed, `stretch_install_system` offers to add it.

## Power configuration and power board firmware

The robot power configuration routes the computer's shutdown, reboot and sleep through the robot's power board. It requires power board firmware `hello_pimu2_v0.1.38p13` or newer. With older firmware, `stretch_update_services` reports a problem and does not apply the power configuration. Update the firmware first:

```bash
stretch_update_firmware
stretch_update_services
```

------
<div align="center"> All materials are Copyright 2020-2026 by Hello Robot Inc. Hello Robot and Stretch are registered trademarks.</div>
